"""Any holder (Phase 3 step 6, row K6; CLAUDE.md §9.7 Kind B; rulings 2026-11-28/29).

The coding pipeline grant (``grant.author_tools: [<toolkit>]``, CLAUDE.md §9.7 Grants) is held by any seat whose
report files briefs, not only the lead's; a spawned child holds the grant its parent sets, within the
parent's own.

Quick: the launch's seat checks (``units.seats.seat_definitions``, as ``graph.runtime`` runs them):
a grant on any seat whose report files briefs, refused where neither the seat, a definition it spawns nor its starting children run its target,
where no (coder, co-lead) pair passes the three vendor rules against the seat's own member, and on a
report that holds no briefs (the librarian's); the preflight item over every template; the vendor
pair a holder's chain opens with (``sandbox.review.select_pipeline_pair``), each rule refused with
the members that pass named; the pipeline's own-loop rule (``harness.pipeline_runtime_problem``).

Slow: production's wiring and turns on the fixture toolkit (``tests/invariants/drivers``: the seats
wired by ``wire_seats`` with the launch's seat edits, the provider network, the author process and
the co-lead's network scripted; the real CI pipeline in its jail, the review hook, the merge queue
and the commit receipt): a worker seat granted the pipeline opens a chain unprompted in its own
turn, the coder writes, CI and the co-lead pass, and the tool lands on the authoring branch with
the ``commit`` receipt under the worker's source; a chain naming a co-lead of the coder's vendor is
refused with the passing pair named and opens nothing; and production's ``run_research`` with the
reviewer seat granted the pipeline commits a small tool from the reviewer's turn.
"""

from __future__ import annotations

from tests.seats import coordinator_definition

import asyncio
import json
import sys
from pathlib import Path

import pytest
import yaml

from tests.test_toolkits_per_unit import configure, two_toolkits  # noqa: F401 — the two-toolkit fixtures


def _models(tmp_path: Path, monkeypatch, *, coder: str = "deepseek", coleads: tuple[str, ...] = ("openai",),
            holders: dict[str, str] | None = None) -> None:
    """A configuration whose ``models.yaml`` gives every required role an ``anthropic`` member but
    the coder (``coder``, on ``openai-codex``), the co-lead group (``coleads``, in order) and the roles
    in ``holders`` (role -> vendor). The rest of the configuration is the repository's."""
    import shutil

    from auto_research.config_paths import CONFIG_DIR_ENV, repo_config_dir
    from auto_research.models import registry
    from tests.invariants import drivers

    config = tmp_path / "config"
    shutil.copytree(repo_config_dir(), config, ignore=shutil.ignore_patterns("models.yaml", ".env*"),
                    dirs_exist_ok=True)

    def member(vendor: str, **extra) -> dict:
        return {"name": f"{vendor}_m", "provider": vendor, "model": "fake", **extra}

    roles = {role: {"members": [member("anthropic")]} for role in sorted(registry.REQUIRED_ROLES)}
    roles["coder"] = {"members": [member(coder, harness="openai-codex", base_url="https://example.invalid/")]}
    roles["analyst_colead"] = {"members": [member(v) for v in coleads]}
    for role, vendor in (holders or {}).items():
        roles[role] = {"members": [member(vendor)]}
    (config / "models.yaml").write_text(yaml.safe_dump({"roles": roles}, sort_keys=False), encoding="utf-8")
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    drivers._clear_config_caches()


# ── quick: the vendor pair (CLAUDE.md §9.7 Kind B) ─────────────────────────────────────────────────────────


def test_the_first_pair_passing_the_three_vendor_rules_is_the_default(tmp_path, monkeypatch):
    from auto_research.sandbox.review import pipeline_pairs, select_pipeline_pair

    _models(tmp_path, monkeypatch, coder="deepseek", coleads=("deepseek", "anthropic", "openai"))
    pair = select_pipeline_pair("anthropic")
    # the deepseek co-lead shares the coder's vendor, the anthropic one the holder's
    assert (pair.coder.provider, pair.colead.config.provider) == ("deepseek", "openai")
    assert [(p.coder.name, p.colead.config.name) for p in pipeline_pairs("anthropic")] == [("deepseek_m", "openai_m")]


@pytest.mark.parametrize(("holder", "coder", "colead", "rule"), [
    pytest.param("deepseek", None, None, "coder ≠ holder", id="coder-is-the-holders-vendor"),
    pytest.param("openai", None, "openai_m", "co-lead ≠ holder", id="colead-is-the-holders-vendor"),
    pytest.param("anthropic", None, "deepseek_m", "coder ≠ co-lead", id="colead-is-the-coders-vendor"),
])
def test_each_vendor_rule_refuses_and_names_the_members_that_pass(holder, coder, colead, rule, tmp_path,
                                                                   monkeypatch):
    from auto_research.sandbox.review import PipelineVendorRefused, select_pipeline_pair

    _models(tmp_path, monkeypatch, coder="deepseek", coleads=("deepseek", "openai", "google"))
    with pytest.raises(PipelineVendorRefused) as refused:
        select_pipeline_pair(holder, coder=coder, colead=colead, holder="analyst_worker_0")
    text = str(refused.value)
    assert rule in text and "analyst_worker_0" in text
    passing = {"deepseek": [], "openai": ["coder deepseek_m (deepseek) with colead google_m (google)"],
               "anthropic": ["coder deepseek_m (deepseek) with colead openai_m (openai)",
                             "coder deepseek_m (deepseek) with colead google_m (google)"]}[holder]
    if passing:
        assert "Pairs that pass: " + "; ".join(passing) in text
    else:
        assert "no pair of the coder and analyst_colead roles" in text and "Add a member of another vendor" in text


def test_a_member_name_outside_its_role_is_refused_with_the_roles_members(tmp_path, monkeypatch):
    from auto_research.sandbox.review import PipelineVendorRefused, select_pipeline_pair

    _models(tmp_path, monkeypatch, coleads=("openai", "google"))
    with pytest.raises(PipelineVendorRefused, match="nobody is not a member of the analyst_colead role; its "
                                                    "members are openai_m, google_m"):
        select_pipeline_pair("anthropic", colead="nobody")
    assert select_pipeline_pair("anthropic", colead="google_m").colead.config.provider == "google"


def test_the_preflight_refuses_a_granting_template_no_pair_serves(tmp_path, monkeypatch):
    from auto_research.sandbox.review import check_author_reviewer_decorrelation

    # No shipped template grants authoring (step 6a row S: the coordinator's seat does, checked with the
    # launch's seats); a template that does is checked against its role's first member.
    _models(tmp_path, monkeypatch)
    _grant_the_analyst_template(tmp_path)
    check_author_reviewer_decorrelation()  # anthropic analyst, deepseek coder, openai co-lead
    _models(tmp_path, monkeypatch, holders={"analyst": "deepseek"})  # the analyst shares the coder's vendor
    _grant_the_analyst_template(tmp_path)
    with pytest.raises(ValueError, match="analyst's coding pipeline .*coder ≠ holder"):
        check_author_reviewer_decorrelation()


def _grant_the_analyst_template(tmp_path) -> None:
    """The configuration's analyst template granted the coding pipeline on research_toolkit."""
    template = tmp_path / "config" / "units" / "analyst.yaml"
    data = yaml.safe_load(template.read_text(encoding="utf-8"))
    data["grant"]["author_tools"] = ["research_toolkit"]
    template.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_the_vendor_check_refuses_definitions_that_do_not_load(tmp_path, monkeypatch):
    """A template that does not load is refused by the check, naming it, never read as no template (a
    swallowed load failure once let a granting template go unchecked)."""
    from auto_research.sandbox.review import check_author_reviewer_decorrelation
    from auto_research.units.definitions import DefinitionError

    _models(tmp_path, monkeypatch)
    template = tmp_path / "config" / "units" / "analyst.yaml"
    template.write_text(template.read_text(encoding="utf-8").replace("model: analyst ", "model: no_such_role "),
                        encoding="utf-8")
    with pytest.raises(DefinitionError, match="analyst.yaml: model: unknown name 'no_such_role'"):
        check_author_reviewer_decorrelation()


# ── quick: the launch's seat checks ──────────────────────────────────────────────────────────────

#: The definitions every shipped template may spawn.
SPAWN = ["analyst", "librarian_io", "reviewer"]


def _authors(*toolkits) -> dict:
    """A seat edit: the grant spawning what the templates spawn and authoring into ``toolkits``."""
    return {"grant": {"spawn": list(SPAWN), "author_tools": list(toolkits)}}


def _seats(edits, *, vendors=None, workers: int = 1, children=None):
    from auto_research.agents.roles import AnalystAgent, LibrarianIOAgent, ReviewerAgent
    from types import SimpleNamespace

    from auto_research.models import resolve
    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import seat_definitions
    from tests.seats import coordinator_definition

    classes = {"reviewer": ReviewerAgent, "librarian_io": LibrarianIOAgent, "analyst_lead": AnalystAgent,
               **{f"analyst_worker_{i}": AnalystAgent for i in range(workers)}}
    # Each seat's template as the default topology runs it (the coordinator its seat edits over ``analyst``).
    templates = {name: coordinator_definition() if name == "analyst_lead" else
                 definition_of("analyst" if name.startswith("analyst_") else name) for name in classes}
    members = {name: resolve(((edits or {}).get(name) or {}).get("model", t.model)).handles[0].config
               for name, t in templates.items()}
    # A seat given only a vendor: a stand-in member of that provider (no model id, so no media to judge).
    members.update({name: SimpleNamespace(provider=provider) for name, provider in (vendors or {}).items()})
    return seat_definitions(templates, edits, classes=classes, members=members, children=children)


def test_no_template_grants_authoring_and_the_coordinators_seat_does():
    """CLAUDE.md §9.7 Grants, step 6a row S: no template authors; the default topology's coordinating seat
    authors into research_toolkit (its seat edits)."""
    from auto_research.schemas.topology import default_topology
    from auto_research.units.definitions import load_definitions

    authors = {name: d.grant.author_tools if d.grant is not None else None for name, d in load_definitions().items()}
    assert authors == {"analyst": (), "librarian_io": (), "reviewer": (), "overseer": None, "colead": None}
    (lead,) = [s for s in default_topology().seats if s.name == "analyst_lead"]
    assert lead.edits["grant"]["author_tools"] == ["research_toolkit"]


def test_any_seat_whose_report_files_briefs_may_hold_the_grant(tmp_path, monkeypatch):
    _models(tmp_path, monkeypatch)
    seats = _seats({"analyst_worker_0": _authors("research_toolkit"), "reviewer": _authors("research_toolkit")})
    assert {n for n, d in seats.items() if d.author_toolkit} == {"analyst_lead", "analyst_worker_0", "reviewer"}


@pytest.mark.parametrize(("edits", "says"), [
    pytest.param({"librarian_io": _authors("research_toolkit")},
                 "seat librarian_io: grant.author_tools: the report 'literature_report' holds no briefs",
                 id="no-brief-workspace"),
    pytest.param({"analyst_lead": _authors("research_toolkit", "research_toolkit")},
                 "seat analyst_lead: grant.author_tools: research_toolkit, research_toolkit name 2 toolkits",
                 id="two-toolkits"),
])
def test_a_grant_that_cannot_work_is_refused_at_launch(edits, says, tmp_path, monkeypatch):
    from auto_research.units.seats import SeatError

    _models(tmp_path, monkeypatch)
    with pytest.raises(SeatError) as refused:
        _seats(edits)
    assert says in str(refused.value)


def test_a_holder_seat_on_the_coders_vendor_is_refused_naming_its_member(tmp_path, monkeypatch):
    from auto_research.units.seats import SeatError

    _models(tmp_path, monkeypatch)
    # Worker seat 0 runs its role's first member; a seat passed in runs its own (its vendor given).
    with pytest.raises(SeatError, match="seat analyst_worker_0: grant.author_tools: .*analyst_worker_0 is deepseek"):
        _seats({"analyst_worker_0": _authors("research_toolkit")}, vendors={"analyst_worker_0": "deepseek"})


def test_a_holders_target_is_run_by_a_unit_it_starts_with_per_holder(tmp_path, monkeypatch, two_toolkits):
    """Restored at step 6a row D2: a holder's target counts only the toolkits of the holder, the templates
    its grant spawns and its own starting children; another holder's child running it does not count."""
    from auto_research.units.seats import SeatError
    from tests.test_toolkits_per_unit import BETA

    refused = f"seat reviewer: grant.author_tools: no unit could call a tool committed to {BETA}"
    with pytest.raises(SeatError, match=refused):
        _seats({"reviewer": _authors(BETA)}, workers=2)
    on_beta = {"reviewer": _authors(BETA), "analyst_worker_1": {"toolkits": [BETA]}}
    with pytest.raises(SeatError, match=refused):  # a seat on it that is not the reviewer's child
        _seats(on_beta, workers=2)
    # Two holders on two toolkits, each reaching a child on its target: one pipeline per holder, accepted.
    seats = _seats(on_beta, workers=2, children={"reviewer": ["analyst_worker_1"],
                                                 "analyst_lead": ["analyst_worker_0"]})
    assert seats["reviewer"].author_toolkit == BETA and seats["analyst_lead"].author_toolkit != BETA


def test_a_seat_file_written_before_the_allow_list_is_refused_naming_the_change(tmp_path):
    """A run launched before row K6 holds ``coding_pipeline`` and ``grant.children`` in its seat files;
    reading one back (a resume's first read, ``check_seat_topology``) refuses it, naming the change."""
    from auto_research.config_paths import repo_config_dir
    from auto_research.units.seats import SeatError, read_seat

    old = yaml.safe_load((repo_config_dir() / "units" / "analyst.yaml").read_text(encoding="utf-8"))
    old["coding_pipeline"] = "research_toolkit"
    old["grant"].pop("author_tools")
    old["grant"]["children"] = old["grant"].pop("spawn")
    path = tmp_path / "analyst.yaml"
    path.write_text(yaml.safe_dump(old), encoding="utf-8")
    with pytest.raises(SeatError, match="written before a unit's grant became its allow-list .*start a new run"):
        read_seat(path)


# ── quick: the grant a parent sets at a spawn (CLAUDE.md §9.7 Grants) ─────────────────────────────


def _spawner(parent_grant):
    from auto_research.units import Run, RunScope
    from auto_research.units.definitions import definition_of
    from auto_research.units.spawn import Spawner

    spawner = Spawner(Run(max_agents=20, max_depth=5, scope=RunScope(
        read=frozenset({"run", "papers", "toolkits", "runs", "software"}), write=frozenset({"own"}), network=True,
        environments=frozenset())), context=None)
    reviewer = definition_of("reviewer").model_copy(update={"grant": parent_grant})
    spawner.run.start(reviewer, instance="reviewer")
    return spawner


@pytest.mark.parametrize(("grant", "says"), [
    pytest.param({"spawn": ["analyst", "reviewer"]}, "grant.spawn names reviewer, which reviewer's grant does not",
                 id="spawn-beyond"),
    pytest.param({"author_tools": ["research_toolkit"]},
                 "grant.author_tools names research_toolkit, which reviewer's grant does not", id="author-beyond"),
    pytest.param({"spawn": ["Not A Name"]}, "grant.spawn.0: String should match pattern", id="invalid"),
    pytest.param(["analyst"], "give the child's grant as an object", id="not-an-object"),
    pytest.param({"max_agents": 30}, "max_agents", id="cap-above"),
])
def test_a_childs_grant_beyond_its_parents_is_refused_and_nothing_is_recorded(grant, says, tmp_path, monkeypatch):
    from auto_research.schemas.unit import Grant

    _models(tmp_path, monkeypatch)
    spawner = _spawner(Grant(spawn=("analyst",), max_agents=10))
    before = dict(spawner.run.instances)
    outcome = asyncio.run(spawner.spawn("reviewer", "analyst", "judge", "do x", call="c1", grant=grant))
    assert outcome.is_error and outcome.text.startswith("spawn was refused: ") and says in outcome.text
    assert spawner.run.instances == before and not spawner.children


@pytest.mark.parametrize(("holders", "says"), [
    pytest.param({"analyst": "deepseek"}, "coder ≠ holder", id="no-passing-pair"),
    pytest.param(None, "names the runtime 'claude-agent-sdk'", id="off-our-loop"),
])
def test_a_child_grant_that_cannot_work_is_refused_at_the_spawn(holders, says, tmp_path, monkeypatch):
    from auto_research.schemas.unit import Grant

    _models(tmp_path, monkeypatch, holders=holders)
    if holders is None:  # the worker role's member on an SDK runtime
        import os

        config = Path(os.environ["AUTO_RESEARCH_CONFIG_DIR"]) / "models.yaml"
        data = yaml.safe_load(config.read_text(encoding="utf-8"))
        data["roles"]["analyst"]["members"][0]["harness"] = "claude-agent-sdk"
        config.write_text(yaml.safe_dump(data), encoding="utf-8")
        from tests.invariants import drivers

        drivers._clear_config_caches()
    spawner = _spawner(Grant(spawn=("analyst",), author_tools=("research_toolkit",)))
    outcome = asyncio.run(spawner.spawn("reviewer", "analyst", "worker", "do x", call="c1",
                                        grant={"author_tools": ["research_toolkit"]}))
    assert outcome.is_error and "spawn was refused: grant" in outcome.text and says in outcome.text
    assert list(spawner.run.instances) == ["reviewer"]


def test_a_unit_whose_grant_spawns_nothing_declares_no_spawn_tool():
    """An empty ``spawn`` list declares no spawn tool (least privilege, CLAUDE.md §9.7 Grants)."""
    from auto_research.schemas.unit import Grant
    from auto_research.units.definitions import definition_of
    from auto_research.units.spawn import SpawnRight

    spawner = _spawner(Grant())
    assert spawner.run.instances["reviewer"].definition.grant == Grant()

    class Unitish:
        definition = definition_of("reviewer").model_copy(update={"grant": Grant()})
        spawn_right = None

    spawner._grant(Unitish, "reviewer")
    assert Unitish.spawn_right is None
    Unitish.definition = definition_of("reviewer")
    spawner._grant(Unitish, "reviewer")
    assert isinstance(Unitish.spawn_right, SpawnRight) and Unitish.spawn_right.children == tuple(SPAWN)


def test_the_spawn_tool_offers_a_grant_within_the_parents_own():
    from auto_research.agents.react import spawn_tool_def

    grant = spawn_tool_def(SPAWN, ("research_toolkit",))["input_schema"]["properties"]["grant"]
    assert grant["properties"]["spawn"]["items"]["enum"] == SPAWN
    assert grant["properties"]["author_tools"]["items"]["enum"] == ["research_toolkit"]
    assert "author_tools" not in spawn_tool_def(SPAWN)["input_schema"]["properties"]["grant"]["properties"]
    assert spawn_tool_def(SPAWN)["input_schema"]["required"] == ["definition", "name", "brief"]


# ── quick: the pipeline's own-loop rule ──────────────────────────────────────────────────────────


def test_a_holder_runs_on_our_loop_the_pipelines_own_rule(tmp_path, monkeypatch):
    from auto_research.sandbox.coder.harness import pipeline_runtime_problem
    from auto_research.units.definitions import definition_of

    _models(tmp_path, monkeypatch)
    lead = coordinator_definition()
    assert pipeline_runtime_problem(lead) is None
    assert pipeline_runtime_problem(definition_of("analyst")) is None  # no grant: nothing to check
    config = Path(__import__("os").environ["AUTO_RESEARCH_CONFIG_DIR"]) / "models.yaml"
    data = yaml.safe_load(config.read_text(encoding="utf-8"))
    data["roles"]["analyst"]["members"][0]["harness"] = "claude-agent-sdk"
    config.write_text(yaml.safe_dump(data), encoding="utf-8")
    from tests.invariants import drivers

    drivers._clear_config_caches()
    problem = pipeline_runtime_problem(lead)
    assert problem is not None and "names the runtime 'claude-agent-sdk'" in problem and "auto_research" in problem


# ── slow: a worker seat holding the grant authors a tool in its own turn ─────────────────────────


@pytest.mark.slow
def test_a_worker_seat_holding_the_grant_opens_a_chain_unprompted_and_commits_under_its_source(tmp_path):
    from tests.invariants.drivers import NEW_TOOL, run_chain

    chain = asyncio.run(run_chain(tmp_path, holder="worker"))
    turn, run = chain.worker, chain.run
    assert turn.error is None and turn.filed, [(r.name, r.text) for r in turn.tool_results]
    # The worker's own turn opened the chain (no lead's cycle, no worker's request before it).
    assert [r.name for r in turn.tool_results][:2] == ["author_chain", "submit_for_review"]
    assert not chain.run.seats["lead"].definition.author_toolkit  # the lead's grant was withdrawn
    # One commit, landed on the authoring branch, its receipt under the worker's own source.
    assert chain.status == "" and len(chain.log) == 1 and chain.log[0].endswith(f"Add {NEW_TOOL}")
    commits = turn.receipts.receipts(kind="commit")
    assert len(commits) == 1 and commits[0].source == run.source("worker")
    assert chain.tips[chain.branch] == chain.log[0].split()[0]
    assert len(run.colead_calls()) == 2  # the co-lead (openai) reviewed it; the holder is deepseek
    # The link's cut is recorded under the worker's turn (review A1), and its open names the layout (B5).
    turn = next(e["data"]["turn"] for e in turn.events if e["event"] == "unit.turn.start")
    cuts = [e["data"] for e in chain.worker.events if e["event"].endswith("analyst.tool.compacted")]
    assert cuts and all((c.get("history") or {}).get("turn") == turn for c in cuts), (turn, cuts)
    (opened,) = [e["data"] for e in chain.worker.events if e["event"] == "pipeline.link.open"]
    assert (opened["coder"], opened["colead"]) == ("anthropic_stand_in", "openai_stand_in")


@pytest.mark.slow
def test_a_chain_naming_a_colead_of_the_coders_vendor_opens_nothing_and_names_the_passing_pair(tmp_path):
    from tests.invariants.drivers import brief_step, open_run

    async def run_it():
        async with open_run(tmp_path, pipeline=True, holder="worker", pipeline_colead=("anthropic", "openai")) as run:
            name, args = brief_step()
            turn = await run.turn("worker", [(name, {**args, "colead_member": "anthropic_stand_in"}),
                                             *run.file_script("worker")])
            return run, turn

    run, turn = asyncio.run(run_it())
    refused = turn.results_named("author_chain")[0]
    assert refused.is_error and "nothing was filed" in refused.text and "coder ≠ co-lead" in refused.text
    assert ("Pairs that pass: coder anthropic_stand_in (anthropic) with colead openai_stand_in (openai)"
            in refused.text)
    assert turn.filed and not turn.commits() and not run.colead_calls()
    assert not any(e["event"] == "pipeline.link.open" for e in turn.events)


# ── slow: production's run_research, the reviewer seat holding the grant ─────────────────────────


def _pipeline_research(tmp_path: Path, monkeypatch, config: dict | None = None):
    """The fixture toolkit with no store tool and a configuration as the oracle's pipeline runs read
    them: the coder an ``anthropic`` member on ``claude-agent-sdk`` (the scripted author process), the
    co-lead ``openai`` (its network scripted), every other role a ``google`` member (a child's network),
    the networks outside the code under test faked and the preflight's paid checks left out. Returns
    ``(run_id, the co-lead's network, the children's network, the coder's script, the toolkit root)``."""
    from auto_research.agents import roles
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.models import keys, registry
    from auto_research.sandbox import merge_flow
    from auto_research.sources import WebSource, downloads
    from tests.fixtures import toolkit as fixture
    from tests.invariants import drivers

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    for name, value in drivers._STAND_IN_KEYS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(keys, "_POOLS", {})
    prefix = Path(sys.prefix)
    root = fixture.build_toolkit(tmp_path / "toolkit", env_base=prefix.name)
    drivers._drop_store_tools(root)
    config_dir = fixture.write_config(tmp_path / "config", root, analysis_prefix=prefix,
                                      **{**drivers._DEFAULT_CONFIG, "tool_author_submit_cap": 1, **(config or {})})

    def member(vendor: str, **extra) -> dict:
        return {"name": f"{vendor}_stand_in", "provider": vendor, "model": "fake", **extra}

    roles_yaml = {role: {"members": [member("google")]} for role in sorted(registry.REQUIRED_ROLES)}
    roles_yaml["coder"] = {"members": [member("anthropic", harness="claude-agent-sdk")]}
    roles_yaml["analyst_colead"] = {"members": [member("openai")]}
    # The run's overseer (every run holds it, row ON), a member of its own on the children's vendor.
    roles_yaml["overseer"] = {"members": [{**member("google"), "name": "overseer_stand_in"}]}
    (config_dir / "models.yaml").write_text(yaml.safe_dump({"roles": roles_yaml}, sort_keys=False), encoding="utf-8")
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config_dir))
    drivers._clear_config_caches()
    monkeypatch.setattr(downloads, "download_pdf", drivers._download)
    monkeypatch.setattr(WebSource, "search", drivers._web_search)
    monkeypatch.setattr(WebSource, "fetch", drivers._web_fetch)
    monkeypatch.setattr(roles, "_default_sources", drivers._sources)
    colead_net, child_net = drivers.ScriptedProvider(), drivers.ScriptedProvider()
    google = drivers._Network({"google_stand_in": child_net, "overseer_stand_in": drivers.approving_overseer()})
    vendors = {"openai": colead_net, "google": google}
    monkeypatch.setattr(registry, "provider_for", lambda vendor: vendors.get(vendor) or drivers._Unscripted(vendor))
    coder = drivers._CoderScript()
    monkeypatch.setattr(merge_flow, "_default_sdk_client_factory",
                        lambda options: drivers._ScriptedCoderClient(options, coder))

    async def database_only(*, human_handler=None, monitor=None):
        from auto_research.storage import check_database_health

        check_database_health()  # the one preflight step a seat sees; the rest is the launch checklist

    monkeypatch.setattr("auto_research.graph.runtime.run_preflight", database_only)
    return "holder-run", colead_net, child_net, coder, root


async def _launch_holder(reviewer_net, run_id, tmp_path, seats):
    """``run_research`` on the default topology's three seats with ``seats`` (instance -> edits): the
    reviewer on ``reviewer_net`` (each seat names its template's model, so the unit stood in keeps its own),
    the librarian never reached, the coordinator on a model never called."""
    from auto_research import run_research
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.models.types import ModelHandle, RoleModelConfig
    from auto_research.schemas import ResearchRequest
    from auto_research.schemas.topology import COORDINATOR_EDITS, SeatSpec, Topology
    from tests.invariants.drivers import QUESTION
    from tests.seats import no_call_lead, stand_in
    from tests.doubles import NeverBriefedUnit

    reviewer = ReviewerAgent(model=ModelHandle(
        role="reviewer", provider=reviewer_net,
        config=RoleModelConfig(name="fake", provider="deepseek", model="fake")))
    topology = Topology(name="holder", seats=(
        SeatSpec(name="reviewer", definition="reviewer", human=True,
                 edits={"model": "reviewer", **seats.get("reviewer", {})}),
        SeatSpec(name="librarian_io", definition="librarian_io", parent="reviewer", edits={"model": "librarian_io"}),
        SeatSpec(name="analyst_lead", definition="analyst", parent="reviewer",
                 edits={**COORDINATOR_EDITS, "model": "analyst", **seats.get("analyst_lead", {})}),
    ))
    with pytest.MonkeyPatch.context() as patch:
        stand_in(patch, reviewer=reviewer, librarian_io=NeverBriefedUnit(), analyst_lead=no_call_lead())
        result = await run_research(
            ResearchRequest(question=QUESTION), topology=topology, retrieval=None, chatter=10, run_id=run_id,
            monitor_jsonl=tmp_path / "monitor.jsonl", report_formats=[],
        )
    from tests.test_spawn import overseer_errors

    assert not (errors := overseer_errors()), f"a script of the google vendor failed: {errors[0]}"  # row ON
    return result


def _rows(tmp_path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]


@pytest.mark.slow
def test_the_reviewer_seat_holding_the_grant_commits_a_small_tool_through_run_research(tmp_path, monkeypatch):
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.fixtures.toolkit import TOOLKIT_NAME, git
    from tests.invariants import drivers
    from tests.invariants.drivers import NEW_TOOL, brief_step, coder_edit, report_content, review_script, submit_step

    run_id, colead_net, _, coder, root = _pipeline_research(tmp_path, monkeypatch)
    head = git(root, "rev-parse", "HEAD").strip()
    reviewer_net = drivers.ScriptedProvider()
    coder.load([coder_edit()])
    colead_net.load(review_script(True))
    reviewer_net.load([
        brief_step(), submit_step(),
        ("write_report", {"content": report_content("reviewer", claim="A band-totals tool was added to the toolkit.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    seats = {"analyst_lead": _authors(), "reviewer": _authors(TOOLKIT_NAME)}

    asyncio.run(asyncio.wait_for(_launch_holder(reviewer_net, run_id, tmp_path, seats), timeout=300))

    assert not reviewer_net.errors and not colead_net.errors and not coder.errors
    assert not reviewer_net.script and not colead_net.script and not coder.script
    log = git(root, "log", "--format=%H %s", f"{head}..HEAD").strip().splitlines()
    assert len(log) == 1 and log[0].endswith(f"Add {NEW_TOOL}")
    commits = ReceiptStore.for_run(run_dir(run_id)).receipts(kind="commit")
    assert len(commits) == 1 and commits[0].source == "rev"
    assert any(r["event"] == "pipeline.link.open" and r["actor"] == "reviewer" for r in _rows(tmp_path))


@pytest.mark.slow
def test_a_spawned_child_keeps_the_grant_its_parent_sets_and_authors_under_its_own_source(tmp_path, monkeypatch):
    """CLAUDE.md §9.7 Grants: the reviewer, holding the grant, spawns a worker child with ``author_tools`` from
    its own; the child's seat file holds that grant, its turn declares the pipeline, and it commits a
    tool under its own receipt source."""
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.fixtures.toolkit import TOOLKIT_NAME, git
    from tests.invariants import drivers
    from tests.invariants.drivers import NEW_TOOL, brief_step, coder_edit, report_content, review_script, submit_step

    run_id, colead_net, child_net, coder, root = _pipeline_research(tmp_path, monkeypatch)
    head = git(root, "rev-parse", "HEAD").strip()
    reviewer_net = drivers.ScriptedProvider()
    coder.load([coder_edit()])
    colead_net.load(review_script(True))
    child_net.load([
        brief_step(), submit_step(),
        ("write_report", {"content": report_content("worker", claim="The band-totals tool was added.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": "tool_adder", "brief": f"Add the tool {NEW_TOOL} to the toolkit.",
                   "grant": {"author_tools": [TOOLKIT_NAME]}}),
        ("wait_for_reply", {"timeout_s": 240}),
        ("write_report", {"content": report_content("reviewer", claim="A child added a band-totals tool.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    seats = {"analyst_lead": _authors(),
             "reviewer": {"grant": {"spawn": ["analyst"], "author_tools": [TOOLKIT_NAME]}}}

    asyncio.run(asyncio.wait_for(_launch_holder(reviewer_net, run_id, tmp_path, seats), timeout=400))

    assert not reviewer_net.errors and not child_net.errors and not colead_net.errors and not coder.errors
    assert not child_net.script and not coder.script
    rows = _rows(tmp_path)
    child = next(r["actor"] for r in rows if r["event"] == "unit.spawn" and r["data"].get("parent") == "reviewer"
                 and r["data"].get("call"))  # the starting seats under the reviewer were opened with no call
    seat = next(r for r in rows if r["event"] == "unit.seat" and r["actor"] == child)
    held = yaml.safe_load(Path(seat["data"]["path"]).read_text(encoding="utf-8"))["grant"]
    assert held == {"spawn": [], "author_tools": [TOOLKIT_NAME], "max_agents": None, "max_depth": None}
    log = git(root, "log", "--format=%H %s", f"{head}..HEAD").strip().splitlines()
    assert len(log) == 1 and log[0].endswith(f"Add {NEW_TOOL}")
    source = next(r["data"]["source"] for r in rows if r["event"] == "spawn.task" and r["actor"] == child)
    commits = ReceiptStore.for_run(run_dir(run_id)).receipts(kind="commit")
    assert len(commits) == 1 and commits[0].source == source


def test_a_workers_tool_brief_open_at_turn_end_is_locked_and_minted_with_its_turn(tmp_path):
    """A holder worker's tool brief that reaches ``turn_end`` without its link closing (a link never
    opened) is locked and minted with the turn's reports by its report surface's lock, under the
    worker's store and source, as the lead's are (``guard.report``, row K6); a worker's ``tool_request``
    brief is locked unminted, as before."""
    from auto_research.agents.react import BriefReport, ReportWorkspace, SandboxToolProvider
    from auto_research.guard.report import surface_of
    from auto_research.provenance import ReceiptStore
    from auto_research.schemas import AnalystReport, AnalystToolRequest, ToolSpec
    from tests.invariants.drivers import brief_step

    store = ReceiptStore.for_run(tmp_path / "run")
    workspace = ReportWorkspace(report_path=tmp_path / "r.jsonl", report_model=AnalystReport, catalog={})
    spec = ToolSpec.model_validate(brief_step()[1]["links"][0])
    workspace.briefs["spec1"] = BriefReport(id="spec1", value=spec)
    request = AnalystToolRequest(arguments=[], returns=[], science_context="c", expected_behavior="b",
                                 proposed_tool_name="t")
    workspace.briefs["tool_request"] = BriefReport(id="tool_request", value=request)
    provider = SandboxToolProvider.__new__(SandboxToolProvider)
    provider.report_workspace, provider.receipts, provider.receipt_source = workspace, store, "analyst_worker_0"
    surface_of(provider).lock()
    assert workspace.locked and all(b.locked_by == "turn_end" for b in workspace.briefs.values())
    minted = workspace.briefs["spec1"].receipt
    assert minted is not None and minted.startswith("analyst_worker_0:") and store.get(minted) is not None
    assert workspace.briefs["tool_request"].receipt is None


@pytest.mark.slow
def test_a_holder_asked_a_job_authors_in_the_answer_turn_and_a_text_does_not(tmp_path):
    """Main's ruling B1: a message is for conversation, a job is for work. A worker holder woken by a
    text is answered that ``author_chain`` runs in a fresh turn (the resumed turn stays read-only); asked
    a job, its answer turn opens a chain, the coder writes, CI and the co-lead pass, and the tool lands
    under its source, the link's cut recorded under the answer turn's id."""
    from tests.fixtures.toolkit import git
    from tests.invariants.drivers import (
        NEW_TOOL, brief_step, coder_edit, open_run, report_tools, review_script, submit_step,
    )

    job = "# question\nAdd the band totals tool.\n# wanted\nThe tool committed to the toolkit.\n"
    answer = "# status\nsucceeded\n# answer\nThe band totals tool was added.\n"

    async def go():
        # The holder's earlier turns are compacted by code alone (no fork call), so the scripts below
        # answer the turns this cell judges.
        config = {"tool_author_submit_cap": 1, "compaction_cold_min_tokens": 10_000_000}
        async with open_run(tmp_path, pipeline=True, holder="worker", config=config) as run:
            first = await run.turn("worker", run.file_script("worker"))
            _, _, end = report_tools("worker")
            texted = await run.resume("worker", [brief_step(), (end, {"summary": "done"})],
                                      sender="reviewer", text="Add the band totals tool yourself.")
            head = git(run.toolkit_root, "rev-parse", "HEAD").strip()
            run._load_aux(coder=[coder_edit()], colead=review_script(True))
            run.models["worker"].load([brief_step(), submit_step(), ("write_report", {"content": answer}),
                                       ("turn_end", {"summary": "answered"})])
            mark = len(run._ledger_events())
            asker, holder = run.unit("reviewer"), run.unit("worker")
            await run.spawner.ask(asker, holder, job, call="c9_0", peers=run.router.directory(asker))
            asked = run.spawner.jobs[f"{asker}/c9_0"]
            await asyncio.wait_for(asyncio.shield(asked.task), timeout=240)
            log = git(run.toolkit_root, "log", "--format=%H %s", f"{head}..HEAD").strip().splitlines()
            return run, first, texted, asked, run._ledger_events()[mark:], log

    run, first, texted, asked, rows, log = asyncio.run(go())
    assert first.filed
    refused = texted.results_named("author_chain")[0]
    assert refused.is_error and "author_chain runs in a fresh turn" in refused.text
    assert asked.status == "answered", asked
    assert len(log) == 1 and log[0].endswith(f"Add {NEW_TOOL}")
    commits = run.receipts.receipts(kind="commit")
    assert len(commits) == 1 and commits[0].source == run.source("worker")
    turn = next(r["data"]["turn"] for r in rows if r["event"] == "unit.turn.start" and r.get("actor") == run.unit("worker"))
    cuts = [r["data"] for r in rows if r["event"].endswith("analyst.tool.compacted")]
    assert cuts and all((c.get("history") or {}).get("turn") == turn for c in cuts), (turn, cuts)



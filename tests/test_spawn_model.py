"""The parent picks the child's model at spawn (row 6a M; user ruling 2026-11-30, decision 5; ``units.spawn``).

A seat's or a spawn's ``model`` names a role or one member of it, ``<role>/<member>``, resolved by one
function (``models.registry.resolve``). Quick: the spawn tool's choices rendered from config (vendor,
the meter's price, image support, each definition's default), and the spawn registry's refusals through
its own entry (``Spawner.spawn``): a model not among the choices, a text-only member for a kind sent
images, a member whose runtime cannot hold a coding pipeline, a vendor clash for a pipeline-holding
child; a starting seat's edit naming a text-only member. Slow: production's ``run_research`` on the spawn
tests' scripted run (``tests/test_spawn.py``): the chosen member runs the child (its provider sees the
member's model id), the choice is on the seat file and ``unit.spawn``, and a run killed after the spawn
resumes the child on its member.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
import yaml

#: A models.yaml for the quick tests: each unit-facing role with a member of its own, a text-only one
#: (zai glm-5.3: images false in config/model_capabilities.yaml), one on an SDK runtime, and the
#: pipeline's coder (anthropic) and co-lead (google).
_ROLES = {
    "reviewer": [{"name": "rev_claude", "provider": "anthropic", "model": "fake",
                  "priceMTk": {"input": 3.0, "output": 15.0}}],
    "analyst_lead": [{"name": "lead_gpt", "provider": "openai", "model": "fake"}],
    "analyst_worker": [{"name": "worker_gpt", "provider": "openai", "model": "fake"},
                       {"name": "worker_sdk", "provider": "anthropic", "model": "fake",
                        "harness": "claude-agent-sdk"}],
    "librarian_io": [{"name": "lib_glm", "provider": "zai", "model": "glm-5.3"}],
    "coder": [{"name": "coder", "provider": "anthropic", "model": "fake", "harness": "claude-agent-sdk"}],
    "analyst_colead": [{"name": "colead", "provider": "google", "model": "fake"}],
    "status_monitor": [{"name": "monitor", "provider": "openai", "model": "fake"}],
    "overseer": [{"name": "overseer_claude", "provider": "anthropic", "model": "fake"}],
}


def _models(tmp_path, monkeypatch, roles=None) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump({"roles": {role: {"members": members}
                                              for role, members in (roles or _ROLES).items()}}, sort_keys=False),
                    encoding="utf-8")
    monkeypatch.setattr("auto_research.models.registry.models_yaml", lambda: path)


def _spawner(tmp_path, monkeypatch, parent_grant):
    """The spawn registry with ``reviewer`` started, granted ``parent_grant``; its ledger lines in ``rows``."""
    from types import SimpleNamespace

    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.units import Run, RunScope
    from auto_research.units.definitions import definition_of
    from auto_research.units.spawn import Spawner

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    rows: list = []

    class Monitor:
        async def record(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "data": data})

    run = Run(max_agents=20, max_depth=5, scope=RunScope(
        read=frozenset({"run", "papers", "toolkits", "runs", "software"}), write=frozenset({"own"}), network=True,
        environments=frozenset({"ar-analysis"})))
    run.start(definition_of("reviewer").model_copy(update={"grant": parent_grant}), instance="reviewer")
    return Spawner(run, context=SimpleNamespace(run_id="sm", run_control=None, monitor=Monitor())), rows


def test_a_model_names_a_role_or_one_member_of_it(tmp_path, monkeypatch):
    from auto_research.models import load_registry

    _models(tmp_path, monkeypatch)
    registry = load_registry()
    assert [h.config.name for h in registry.resolve("analyst_worker").handles] == ["worker_gpt", "worker_sdk"]
    (handle,) = registry.resolve("analyst_worker/worker_sdk").handles
    assert (handle.role, handle.config.name) == ("analyst_worker", "worker_sdk")
    assert registry.problem("analyst_worker/rev_claude") == (
        "unknown member 'rev_claude' of model role analyst_worker (its members: analyst_worker/worker_gpt, "
        "analyst_worker/worker_sdk)")
    twice = {**_ROLES, "reviewer": [*_ROLES["reviewer"], *_ROLES["reviewer"]]}
    _models(tmp_path, monkeypatch, twice)
    with pytest.raises(ValueError, match="member names repeat in the role: rev_claude"):
        load_registry()


def test_the_spawn_tool_lists_each_choice_with_its_vendor_price_and_images(tmp_path, monkeypatch):
    from auto_research.schemas.unit import Grant
    from auto_research.units.spawn import SpawnRight

    _models(tmp_path, monkeypatch)
    spawner, _rows = _spawner(tmp_path, monkeypatch, Grant(spawn=("analyst_worker", "librarian_io")))
    (spawn,) = [d for d in SpawnRight(spawner, "reviewer", Grant(spawn=("analyst_worker", "librarian_io")))
                .tool_defs() if d["name"] == "spawn"]
    assert "strict" not in spawn
    model = spawn["input_schema"]["properties"]["model"]
    # Every member of the unit-facing roles (the team's definitions' roles), none of the pipeline's,
    # the monitor's or the run's own overseer's.
    assert model["enum"] == ["reviewer/rev_claude", "analyst_lead/lead_gpt", "analyst_worker/worker_gpt",
                             "analyst_worker/worker_sdk", "librarian_io/lib_glm"]
    assert "required" in spawn["input_schema"] and "model" not in spawn["input_schema"]["required"]
    text = model["description"]
    assert text.startswith("The model the child runs on; leave it out for its definition's own "
                           "(analyst_worker: analyst_worker/worker_gpt; librarian_io: librarian_io/lib_glm). "
                           "The choices:\n")
    assert ("- reviewer/rev_claude: anthropic fake on auto_research, $3 / $15 per million input / output tokens, takes images"
            in text.splitlines())
    # The price is the meter's (litellm first, config priceMTk fallback); a member neither prices is shown
    # as unknown, never as free; the image support is the capability table's.
    assert "- analyst_lead/lead_gpt: openai fake on auto_research, price unknown, takes images" in text.splitlines()
    assert any(line.startswith("- librarian_io/lib_glm: zai glm-5.3 on auto_research, ") and line.endswith(", text only, no images")
               for line in text.splitlines())
    # The runtime each member runs on, one word (main's ruling D4).
    assert any(line.startswith("- analyst_worker/worker_sdk: anthropic fake on claude-agent-sdk, ")
               for line in text.splitlines())
    assert len(text.splitlines()) == 1 + len(model["enum"])


@pytest.mark.parametrize(("case", "says"), [
    pytest.param("not-a-choice", "coder/coder is not a model you may choose; choose one the spawn tool lists "
                 "(reviewer/rev_claude, analyst_lead/lead_gpt, analyst_worker/worker_gpt, analyst_worker/worker_sdk, "
                 "librarian_io/lib_glm), or leave model out", id="not-a-choice"),
    # Each refusal names the choices passing every check for this child (review 6a M B1).
    pytest.param("media", "librarian_io/lib_glm does not take images, and a unit of analyst_worker is sent images; choose "
                 "one of reviewer/rev_claude, analyst_lead/lead_gpt, analyst_worker/worker_gpt, analyst_worker/worker_sdk, "
                 "or leave model out", id="text-only-for-a-kind-sent-images"),
    pytest.param("runtime", "analyst_worker/worker_sdk runs on claude-agent-sdk, and a child holding author_tools "
                 "runs on auto_research; choose one of analyst_lead/lead_gpt, analyst_worker/worker_gpt, or leave "
                 "author_tools out of its grant", id="pipeline-holder-on-an-sdk"),
    pytest.param("vendor", "reviewer/rev_claude is from anthropic, and a child holding author_tools needs a vendor "
                 "apart from its coding pipeline's coder and co-lead; choose one of analyst_lead/lead_gpt, "
                 "analyst_worker/worker_gpt, or leave author_tools out of its grant",
                 id="vendor-clash-for-a-pipeline-holder"),
])
def test_a_model_the_child_cannot_run_on_is_refused_saying_what_to_choose(case, says, tmp_path, monkeypatch):
    from auto_research.schemas.unit import Grant

    _models(tmp_path, monkeypatch)
    spawner, rows = _spawner(tmp_path, monkeypatch, Grant(spawn=("analyst_worker",),
                                                          author_tools=("research_toolkit",)))
    model = {"not-a-choice": "coder/coder", "media": "librarian_io/lib_glm",
             "runtime": "analyst_worker/worker_sdk", "vendor": "reviewer/rev_claude"}[case]
    grant = {"author_tools": ["research_toolkit"]} if case in ("runtime", "vendor") else None
    before = dict(spawner.run.instances)
    outcome = asyncio.run(asyncio.wait_for(spawner.spawn(
        "reviewer", "analyst_worker", "kid", "Count the rows.", call="c1", grant=grant, model=model), timeout=30))
    assert outcome.is_error and outcome.text == f"spawn was refused: model: {says}", outcome.text
    ((refused,),) = [[r["data"] for r in rows if r["event"] == "spawn.refused"]]
    assert (refused["rule"], refused["model"]) == ("model", model)
    assert spawner.run.instances == before and not spawner.children


def test_a_child_named_no_model_runs_its_roles_first_member_whose_rules_alone_decide(tmp_path, monkeypatch):
    """Review 6a M B2: a child given ``author_tools`` and no model runs its role's first member
    (worker_gpt, on our loop), so the role's second member on an SDK refuses nothing; the definition
    its rules read names that member. A first member on an SDK is refused, naming it."""
    from auto_research.harness.tools import ToolOutcome
    from auto_research.schemas.unit import Grant

    _models(tmp_path, monkeypatch)
    spawner, rows = _spawner(tmp_path, monkeypatch, Grant(spawn=("analyst_worker",),
                                                          author_tools=("research_toolkit",)))
    seen: list = []

    def checked(definition):  # the grant's checks read the member the child runs
        seen.append(definition.model)
        return original(definition)

    from auto_research.units import spawn as module

    original = module.grant_problem
    monkeypatch.setattr(module, "grant_problem", checked)

    async def judged(parent, brief):  # past every rule of the grant and model: the brief's judging
        return "stop here"

    async def refuse(tool, parent, child, segment, problems, *, data):
        return ToolOutcome(text=problems, is_error=True)

    monkeypatch.setattr(spawner, "_judge_brief", judged)
    monkeypatch.setattr(spawner, "_refuse_brief", refuse)
    grant = {"author_tools": ["research_toolkit"]}
    outcome = asyncio.run(asyncio.wait_for(spawner.spawn(
        "reviewer", "analyst_worker", "kid", "Count the rows.", call="c1", grant=grant), timeout=30))
    assert outcome.text == "stop here" and seen == ["analyst_worker/worker_gpt"]
    assert not [r for r in rows if r["event"] == "spawn.refused"]

    roles = {**_ROLES, "analyst_worker": list(reversed(_ROLES["analyst_worker"]))}
    _models(tmp_path, monkeypatch, roles)
    spawner, rows = _spawner(tmp_path, monkeypatch, Grant(spawn=("analyst_worker",),
                                                          author_tools=("research_toolkit",)))
    outcome = asyncio.run(asyncio.wait_for(spawner.spawn(
        "reviewer", "analyst_worker", "kid", "Count the rows.", call="c1", grant=grant), timeout=30))
    assert outcome.is_error and "worker_sdk" in outcome.text and "worker_gpt" not in outcome.text, outcome.text


def test_a_starting_seats_edit_names_a_member_and_a_text_only_one_is_refused(tmp_path, monkeypatch):
    from auto_research.agents.roles import AnalystWorkerAgent, ReviewerAgent
    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import SeatError, seat_definitions

    roles = {**_ROLES, "reviewer": [*_ROLES["reviewer"], {"name": "rev_glm", "provider": "zai", "model": "glm-5.3"}]}
    _models(tmp_path, monkeypatch, roles)
    templates = {"reviewer": definition_of("reviewer"), "analyst_worker_0": definition_of("analyst_worker")}
    classes = {"reviewer": ReviewerAgent, "analyst_worker_0": AnalystWorkerAgent}
    seats = seat_definitions(templates, {"analyst_worker_0": {"model": "analyst_worker/worker_gpt"}}, classes=classes)
    assert seats["analyst_worker_0"].model == "analyst_worker/worker_gpt"
    with pytest.raises(SeatError, match="seat reviewer: model: unknown member 'nobody' of model role reviewer"):
        seat_definitions(templates, {"reviewer": {"model": "reviewer/nobody"}}, classes=classes)
    with pytest.raises(SeatError, match=r"seat reviewer: model: reviewer/rev_glm runs zai glm-5\.3, which does "
                                        "not take images, and a unit of reviewer is sent images; name a member that takes them"):
        seat_definitions(templates, {"reviewer": {"model": "reviewer/rev_glm"}}, classes=classes)


def test_a_starting_seat_on_a_text_only_member_is_refused_at_launch(tmp_path, monkeypatch):
    """Main's ruling D1 (review 6a M): one image rule at launch, spawn and seat edit. A worker seat with no
    edit runs its role's member of its own index (``graph.runtime._seat_members``, as ``default_workers``
    builds it); the second worker seat on a text-only member is refused at launch with the edit's text."""
    from auto_research.agents.roles import AnalystWorkerAgent
    from auto_research.graph.runtime import _seat_members, _templates
    from auto_research.units.seats import SeatError, seat_definitions

    roles = {**_ROLES, "analyst_worker": [_ROLES["analyst_worker"][0],
                                          {"name": "worker_glm", "provider": "zai", "model": "glm-5.3"}]}
    _models(tmp_path, monkeypatch, roles)
    one = {"analyst_worker_0": AnalystWorkerAgent}
    seat_definitions(_templates(one), None, classes=one, members=_seat_members(_templates(one), None, {}))
    two = {**one, "analyst_worker_1": AnalystWorkerAgent}
    members = _seat_members(_templates(two), None, {})
    assert {name: m.name for name, m in members.items()} == {"analyst_worker_0": "worker_gpt",
                                                              "analyst_worker_1": "worker_glm"}
    with pytest.raises(SeatError, match=r"^seat analyst_worker_1: model: analyst_worker runs zai glm-5\.3, which "
                                        "does not take images, and a unit of analyst_worker is sent images; name a "
                                        "member that takes them$"):
        seat_definitions(_templates(two), None, classes=two, members=members)


# ── slow: production's run_research ───────────────────────────────────────────────────────────

CHILD = "band_counter"


def _run_with_two_worker_members(tmp_path, monkeypatch):
    """The spawn tests' scripted run (``tests.test_spawn._research_run``) whose worker role holds a
    second member, ``analyst_worker/terra`` (openai gpt-5.6-terra); the children's provider records the
    model id each call is sent to."""
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.models import registry
    from tests.invariants import drivers
    from tests.test_spawn import _research_run

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    models_yaml = Path(__import__("os").environ[CONFIG_DIR_ENV]) / "models.yaml"
    config = yaml.safe_load(models_yaml.read_text(encoding="utf-8"))
    config["roles"]["analyst_worker"]["members"].append(
        {"name": "terra", "provider": "openai", "model": "gpt-5.6-terra"})
    models_yaml.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    seen = _record_models(child_net)
    monkeypatch.setattr(registry, "provider_for",
                        lambda vendor: {"openai": child_net}.get(vendor) or drivers._Unscripted(vendor))
    return reviewer_net, child_net, product, run_id, seen


def _record_models(net) -> list[str]:
    """The model id of each call ``net`` answers (the member's ``model``, as a provider is sent it)."""
    seen: list[str] = []
    call = net.call

    async def recorded(messages, config, **kwargs):
        seen.append(config.model)
        return await call(messages, config, **kwargs)

    net.call = recorded
    return seen


def _ledger(tmp_path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]


@pytest.mark.slow
def test_the_chosen_member_runs_the_child_and_is_recorded(tmp_path, monkeypatch):
    from tests.invariants.drivers import CLAIM, report_content
    from tests.test_spawn import _human_report, _launch

    reviewer_net, child_net, _product, run_id, seen = _run_with_two_worker_members(tmp_path, monkeypatch)
    shown: list[str] = []
    reviewer_net.load([
        lambda sent: shown.append(json.dumps(next(d for d in sent.definitions if d["name"] == "spawn"))) or (
            "spawn", {"definition": "analyst_worker", "name": CHILD, "brief": "Say how many rows the product holds.",
                      "model": "analyst_worker/terra"}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([("write_report", {"content": report_content("worker", claim=CLAIM)}),
                    ("turn_end", {"summary": "filed"})])

    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert not reviewer_net.errors and not child_net.errors and not reviewer_net.script and not child_net.script
    assert "analyst_worker/terra: openai gpt-5.6-terra on auto_research" in shown[0]
    # The child ran on the member its parent chose, not its role's first (model "fake").
    assert seen and set(seen) == {"gpt-5.6-terra"}
    rows = _ledger(tmp_path)
    (opened,) = [r["data"] for r in rows if r["event"] == "unit.spawn" and r["actor"] == CHILD]
    assert opened["model"] == "analyst_worker/terra"
    seat = next(r["data"] for r in rows if r["event"] == "unit.seat" and r["actor"] == CHILD)
    assert yaml.safe_load(Path(seat["path"]).read_text(encoding="utf-8"))["model"] == "analyst_worker/terra"
    costs = [r["data"] for r in rows if r["event"] == "cost.call" and r["data"].get("model") == "gpt-5.6-terra"]
    assert costs and {c["role"] for c in costs} == {"analyst_worker"} and {c["member"] for c in costs} == {"terra"}


@pytest.mark.slow
def test_a_resumed_child_runs_on_the_member_its_parent_chose(tmp_path, monkeypatch):
    """The choice is on the child's seat file, which a resume reads back: woken after a stop and resume,
    the child's kept turn is sent to the chosen member."""
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError
    from tests.invariants.drivers import CLAIM, report_content
    from tests.test_orch_resume import _Connector
    from tests.test_spawn import _human_report
    from tests.test_spawn_resume import _fresh_nets, _launch

    reviewer_net, child_net, _product, run_id, seen = _run_with_two_worker_members(tmp_path, monkeypatch)
    human = _Connector()

    async def stop_and_hold(sent):
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "name": CHILD, "brief": "Say what the product holds.",
                   "model": "analyst_worker/terra"}),
        ("wait_for_reply", {"timeout_s": 120}),
        stop_and_hold,
    ])
    child_net.load([("write_report", {"content": report_content("worker", claim="The product holds two rows.")}),
                    ("turn_end", {"summary": "filed"})])
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=False), timeout=300))
    assert not reviewer_net.errors and not child_net.errors and set(seen) == {"gpt-5.6-terra"}

    reviewer_net, child_net = _fresh_nets(monkeypatch)
    resumed = _record_models(child_net)
    human = _Connector()
    child_net.load([("turn_end", {"summary": "read"})])
    reviewer_net.load([
        ("message", {"to": CHILD, "text": "Please say it once more."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=True), timeout=300))

    assert not reviewer_net.errors and not child_net.errors and not child_net.script
    assert resumed == ["gpt-5.6-terra"]

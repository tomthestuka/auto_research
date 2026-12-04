"""A coding pipeline's target serves a unit (CLAUDE.md §9.5; restored at step 6a row D2).

A tool the pipeline commits is called only by units running its toolkit, so a holder's
``grant.author_tools`` target must be a toolkit the holder runs, one a definition its grant may spawn
runs (that definition's template), or, at launch, one a starting child of the holder runs
(``units.definitions.pipeline_target_problem``).

Quick: the launch's topology check (``graph.runtime.check_seat_topology``), a spawn
(``units.spawn.Spawner.spawn``) and a regrant (``Spawner.regrant``), on two declared toolkits
(``tests.test_toolkits_per_unit.two_toolkits``: ``research_toolkit`` and ``beta_toolkit``, the template
``analyst_worker_b`` running beta).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tests.test_toolkits_per_unit import BETA, WORKER_B, configure, two_toolkits  # noqa: F401 — fixtures

SPAWN = ["analyst", "librarian_io", "reviewer"]
REFUSED = f"grant.author_tools: no unit could call a tool committed to {BETA}: "


def _check(*seats):
    """``check_seat_topology`` over a topology of ``seats`` (``SeatSpec`` keyword dicts)."""
    from auto_research.graph.runtime import check_seat_topology
    from auto_research.schemas.topology import SeatSpec, Topology

    topology = Topology(name="target", seats=tuple(SeatSpec(**seat) for seat in seats))
    return asyncio.run(check_seat_topology("pt", topology, resume=False, monitor=None))


def _coordinator(*, spawn=("analyst",), author=BETA):
    from auto_research.schemas.topology import COORDINATOR_EDITS

    edits = {k: v for k, v in COORDINATOR_EDITS.items() if k != "model"}
    return {**edits, "grant": {"spawn": list(spawn), "author_tools": [author]}}


def _team(coordinator, *children):
    return [{"name": "reviewer", "definition": "reviewer", "human": True},
            {"name": "analyst_lead", "definition": "analyst", "parent": "reviewer", "edits": coordinator},
            *({"name": name, "definition": "analyst", "parent": parent, "edits": {"toolkits": [toolkit]}}
              for name, parent, toolkit in children)]


# ── launch ───────────────────────────────────────────────────────────────────────────────────────


def test_the_default_team_and_the_reviewer_alone_pass_through_the_templates_they_spawn():
    """The default coordinator spawns ``analyst``, whose template runs research_toolkit; the experiment's
    R arm (the reviewer alone, authoring research_toolkit) likewise."""
    from auto_research.graph.runtime import launch_topology
    from auto_research.schemas.topology import default_topology

    seats = _check(*(seat.model_dump() for seat in launch_topology(default_topology()).seats))
    assert seats["analyst_lead"].author_toolkit == "research_toolkit"
    seats = _check({"name": "reviewer", "definition": "reviewer", "human": True,
                    "edits": {"grant": {"spawn": SPAWN, "author_tools": ["research_toolkit"]}}})
    assert seats["reviewer"].author_toolkit == "research_toolkit"


def test_a_target_no_unit_the_holder_reaches_runs_is_refused_at_launch(two_toolkits):
    from auto_research.units.seats import SeatError

    with pytest.raises(SeatError, match=f"seat analyst_lead: {REFUSED}the unit holding the grant runs research_toolkit; "
                                        "the definitions its grant may spawn \\(analyst\\) run research_toolkit; add "
                                        f"to its grant.spawn a definition that runs {BETA} \\({WORKER_B}\\)"):
        _check(*_team(_coordinator()))
    # A grandchild on it does not count: the reviewer's own children run research_toolkit only.
    with pytest.raises(SeatError, match=f"seat reviewer: {REFUSED}"):
        _check({"name": "reviewer", "definition": "reviewer", "human": True,
                "edits": {"grant": {"spawn": ["analyst"], "author_tools": [BETA]}}},
               *_team(_coordinator(author="research_toolkit"), ("kid", "analyst_lead", BETA))[1:])


def test_a_target_a_spawn_template_or_a_starting_child_runs_is_accepted_at_launch(two_toolkits):
    by_template = _check(*_team(_coordinator(spawn=("analyst", WORKER_B))))
    assert by_template["analyst_lead"].author_toolkit == BETA
    by_child = _check(*_team(_coordinator(), ("kid", "analyst_lead", BETA)))
    assert by_child["analyst_lead"].author_toolkit == BETA
    # A holder running the target itself, spawning nothing.
    itself = _check(*_team(_coordinator(author="research_toolkit")),
                    {"name": "self_author", "definition": "analyst", "parent": "analyst_lead",
                     "edits": {"toolkits": [BETA], "grant": {"spawn": [], "author_tools": [BETA]}}})
    assert itself["self_author"].author_toolkit == BETA


# ── spawn and regrant ────────────────────────────────────────────────────────────────────────────


def _spawner(tmp_path, monkeypatch):
    """A spawner whose run started the reviewer granted ``analyst`` and ``analyst_worker_b`` and beta's
    pipeline; its context holds no monitor and no run control (the refusal lines go nowhere)."""
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.schemas.unit import Grant
    from auto_research.units import Run, RunScope
    from auto_research.units.definitions import definition_of
    from auto_research.units.spawn import Spawner

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    spawner = Spawner(Run(max_agents=20, max_depth=5, scope=RunScope(
        read=frozenset({"run", "papers", "toolkits", "runs", "software"}), write=frozenset({"own"}), network=True,
        environments=frozenset())), context=SimpleNamespace(run_id="pt", monitor=None, run_control=None))
    reviewer = definition_of("reviewer").model_copy(
        update={"grant": Grant(spawn=("analyst", WORKER_B), author_tools=(BETA,))})
    spawner.run.start(reviewer, instance="reviewer")
    return spawner


def test_a_child_given_a_target_its_grant_reaches_no_unit_of_is_refused_at_the_spawn(tmp_path, monkeypatch,
                                                                                      two_toolkits):
    spawner = _spawner(tmp_path, monkeypatch)
    started = []

    async def life(child, definition, call, brief, ready):  # the child's wiring and turns: past the checks
        started.append(child.instance)
        ready.set_result(None)

    spawner._life = life
    outcome = asyncio.run(spawner.spawn("reviewer", "analyst", "kid", "do x", call="c1",
                                        grant={"spawn": ["analyst"], "author_tools": [BETA]}))
    assert outcome.is_error and outcome.text.startswith(f"spawn was refused: grant: {REFUSED}"), outcome.text
    assert list(spawner.run.instances) == ["reviewer"] and not spawner.children and not started
    # The same child spawning the template on beta: every check passes and the run's table holds it.
    outcome = asyncio.run(spawner.spawn("reviewer", "analyst", "kid", "do x", call="c2",
                                        grant={"spawn": [WORKER_B], "author_tools": [BETA]}))
    assert not outcome.text.startswith("spawn was refused"), outcome.text
    assert spawner.run.instances["kid"].definition.grant.author_tools == (BETA,) and started == ["kid"]


def test_a_regrant_whose_target_the_childs_new_grant_reaches_no_unit_of_is_refused(tmp_path, monkeypatch,
                                                                                    two_toolkits):
    from auto_research.schemas.unit import Grant
    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import add_seat, read_seat
    from auto_research.units.spawn import Child

    spawner = _spawner(tmp_path, monkeypatch)
    child = definition_of("analyst").model_copy(update={"grant": Grant()})
    spawner.run.spawn("reviewer", child, call="c1", name="kid")
    seat = add_seat("pt", "kid", child)
    spawner.children["kid"] = Child(instance="kid", parent="reviewer", definition="analyst", source="kid",
                                    unit=SimpleNamespace(seat=seat), status="filed")
    outcome = asyncio.run(spawner.regrant("reviewer", "kid", {"spawn": ["analyst"], "author_tools": [BETA]}))
    assert outcome.is_error and outcome.text.startswith(f"regrant was refused: grant: {REFUSED}"), outcome.text
    assert read_seat(seat.path, sha256=seat.sha256).definition.grant == Grant()  # the file is as it was
    outcome = asyncio.run(spawner.regrant("reviewer", "kid", {"spawn": [WORKER_B], "author_tools": [BETA]}))
    assert not outcome.is_error, outcome.text
    assert read_seat(seat.path).definition.grant.author_tools == (BETA,)


def _family(tmp_path, monkeypatch, grandchild: str, status: str = "filed"):
    """The reviewer's child ``kid`` (spawning ``analyst_worker_b``, authoring beta) with one child ``gk`` of
    ``grandchild`` in state ``status``, each wired with its seat file as a spawn writes it."""
    from auto_research.schemas.unit import Grant
    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import add_seat
    from auto_research.units.spawn import Child

    spawner = _spawner(tmp_path, monkeypatch)
    kid = definition_of("analyst").model_copy(update={"grant": Grant(spawn=(WORKER_B, "analyst"), author_tools=(BETA,))})
    spawner.run.spawn("reviewer", kid, call="c1", name="kid")
    gk = definition_of(grandchild).model_copy(update={"grant": Grant()})
    spawner.run.spawn("kid", gk, call="c2", name="gk")
    for name, parent, definition, state in (("kid", "reviewer", kid, "filed"), ("gk", "kid", gk, status)):
        spawner.children[name] = Child(instance=name, parent=parent, definition=definition.name, source=name,
                                       unit=SimpleNamespace(seat=add_seat("pt", name, definition)), status=state)
    return spawner


def test_a_regrant_counts_the_childs_live_children(tmp_path, monkeypatch, two_toolkits):
    """Main's ruling on review F1: a regrant counts the children the child has, as launch counts starting
    children; narrowing kid's spawn list keeps beta while its child gk runs beta."""
    spawner = _family(tmp_path, monkeypatch, WORKER_B)
    outcome = asyncio.run(spawner.regrant("reviewer", "kid", {"spawn": [], "author_tools": [BETA]}))
    assert not outcome.is_error, outcome.text


@pytest.mark.parametrize(("grandchild", "status", "says"), [
    pytest.param("analyst", "filed", "its children run research_toolkit", id="child-on-another-toolkit"),
    pytest.param(WORKER_B, "failed", "the definitions its grant may spawn (none) run no toolkit; add", id="ended-child"),
])
def test_a_regrant_whose_children_run_no_target_is_refused(grandchild, status, says, tmp_path, monkeypatch,
                                                         two_toolkits):
    spawner = _family(tmp_path, monkeypatch, grandchild, status)
    outcome = asyncio.run(spawner.regrant("reviewer", "kid", {"spawn": [], "author_tools": [BETA]}))
    assert outcome.is_error and outcome.text.startswith(f"regrant was refused: grant: {REFUSED}"), outcome.text
    assert says in outcome.text, outcome.text

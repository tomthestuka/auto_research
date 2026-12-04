"""A run's team as data (row 6a T1): ``schemas.topology`` and ``units.seats.topology_definitions``."""

from __future__ import annotations

import json

import pytest
import yaml
from pydantic import ValidationError

from auto_research.schemas.topology import (
    RESERVED_NAMES,
    SeatSpec,
    Topology,
    TopologyCaps,
    default_topology,
    instance_name,
    reviewer_only,
)


def _seat(name, definition="analyst", parent="root", **fields):
    return {"name": name, "definition": definition, "parent": parent, **fields}


def _topology(*seats, **fields):
    root = {"name": "root", "definition": "reviewer", "human": True}
    return {"name": "t", "seats": [root, *seats], **fields}


def _refused(data, *needles):
    with pytest.raises(ValidationError) as info:
        Topology.model_validate(data)
    for needle in needles:
        assert needle in str(info.value), str(info.value)


# -- what the data alone decides ------------------------------------------------------------------

@pytest.mark.parametrize("name", ["Analyst Lead", "2nd_worker", "worker_", "a__b", "w" * 41, ""])
def test_a_seat_name_follows_the_spawn_name_rule(name):
    _refused(_topology(_seat(name)), f"name {name!r}: give the seat a name of letters, digits and underscores")


def test_the_spawn_name_and_a_seat_name_are_one_rule():
    from auto_research.units.spawn import SpawnRefused, spawn_name

    assert spawn_name(" Band Ratio ") == instance_name(" Band Ratio ") == "band_ratio"
    with pytest.raises(SpawnRefused, match="name: give the child a name of letters"):
        spawn_name("2nd")
    assert instance_name("2nd") is None


@pytest.mark.parametrize("name", sorted(RESERVED_NAMES))
def test_a_reserved_name_is_refused(name):
    _refused(_topology(_seat(name)), f"name {name!r}: the run reserves it")


def test_the_reserved_names_are_the_ones_spawn_refuses():
    from auto_research.units import spawn

    assert spawn.RESERVED_NAMES is RESERVED_NAMES


def test_a_name_held_twice_is_refused():
    _refused(_topology(_seat("w"), _seat("w")), "seats: w named more than once")


def test_no_root_is_refused():
    _refused({"name": "t", "seats": [_seat("a", parent="b"), _seat("b", parent="a")]},
             "give exactly one seat no parent (the root; found none)")


def test_no_seat_is_refused():
    _refused({"name": "t", "seats": []}, "found none")


def test_two_roots_are_refused():
    _refused(_topology(_seat("other", parent=None)), "found root, other")


def test_an_orphan_is_refused():
    _refused(_topology(_seat("w", parent="lead")), "seat w: parent: lead is not a seat of this topology")


def test_a_cycle_is_refused():
    _refused(_topology(_seat("a", parent="b"), _seat("b", parent="a")),
             "seat a: parent: the seats a -> b -> a report to each other")


def test_a_seat_its_own_parent_is_refused():
    _refused(_topology(_seat("a", parent="a")), "seat a: parent: the seats a -> a report to each other")


def test_the_human_edge_off_the_root_is_refused():
    _refused(_topology(_seat("w", human=True)), "seat w: human: the human edge belongs to the root")


def test_a_root_without_the_human_edge_is_a_topology():
    data = _topology()
    data["seats"][0]["human"] = False
    assert Topology.model_validate(data).seats[0].human is False


def test_an_unknown_seat_field_is_refused():
    _refused(_topology(_seat("w", toolkit="x")), "toolkit", "Extra inputs are not permitted")


def test_another_schema_version_is_refused():
    _refused(_topology(schema_version=2), "schema_version")


def test_a_blank_brief_is_refused():
    _refused(_topology(_seat("w", brief="  ")), "seat w: brief: write the seat's first brief, or null for none")


@pytest.mark.parametrize("caps", [{"max_agents": 0}, {"max_briefs": 0}, {"max_depth": -1}, {"max_agents": "3"},
                                  {"rounds": 3}])
def test_a_cap_that_is_no_count_is_refused(caps):
    _refused(_topology(caps=caps), "caps")


# -- the serialized form ---------------------------------------------------------------------------

def test_a_topology_round_trips_through_yaml_and_json():
    topology = Topology(name="t", caps=TopologyCaps(max_agents=8), seats=(
        SeatSpec(name="reviewer", definition="reviewer", human=True, brief="Answer the question."),
        SeatSpec(name="lead", definition="analyst_lead", parent="reviewer",
                 edits={"grant": {"spawn": ["analyst"], "author_tools": []}}),
    ))
    text = yaml.safe_dump(topology.model_dump(mode="json"), sort_keys=False)
    assert Topology.model_validate(yaml.safe_load(text)) == topology
    assert Topology.model_validate_json(topology.model_dump_json()) == topology
    assert yaml.safe_load(text)["schema_version"] == 1


def test_the_json_schema_describes_seats_and_caps():
    schema = Topology.model_json_schema()
    json.dumps(schema)
    seat = schema["$defs"]["SeatSpec"]
    assert set(seat["properties"]) == {"name", "definition", "parent", "human", "brief", "edits"}
    assert seat["additionalProperties"] is False
    assert set(schema["$defs"]["TopologyCaps"]["properties"]) == {"max_agents", "max_depth", "max_briefs"}


# -- the default team ------------------------------------------------------------------------------

def test_the_default_topology_is_the_reviewer_its_librarian_and_a_coordinating_analyst():
    """Step 6a row S: the default topology is the human's three spawns: the reviewer at the root holding
    the human edge, the librarian and the coordinating analyst under it, the coordinator briefed to
    coordinate and edited to hold the catalog and the coding pipeline (its working analysts are its own
    spawns)."""
    from auto_research.schemas.topology import COORDINATOR_BRIEF, COORDINATOR_EDITS
    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import topology_definitions
    from tests.seats import coordinator_definition

    topology = default_topology()
    assert [(s.name, s.definition, s.parent) for s in topology.seats] == [
        ("reviewer", "reviewer", None), ("librarian_io", "librarian_io", "reviewer"),
        ("analyst_lead", "analyst", "reviewer")]
    assert [s.name for s in topology.seats if s.human] == ["reviewer"]
    assert [(s.name, s.brief, s.edits) for s in topology.seats] == [
        ("reviewer", None, {}), ("librarian_io", None, {}), ("analyst_lead", COORDINATOR_BRIEF, COORDINATOR_EDITS)]
    seats = topology_definitions(topology)
    lead = coordinator_definition()
    assert "model" not in COORDINATOR_EDITS  # no member named in code (main's ruling S2-8)
    assert seats == {"reviewer": definition_of("reviewer"), "librarian_io": definition_of("librarian_io"),
                     "analyst_lead": lead}
    # A plain analyst otherwise (user ruling Q6, 2026-12-04): it executes, with producer keys.
    assert lead.author_toolkit == "research_toolkit" and lead.execution and lead.tool_sets == ("read_file", "web")
    assert dict(lead.reach.stores) == {"db": "producer"} and lead.toolkits == ("research_toolkit",)


def test_the_reviewer_only_topology_is_one_root_seat():
    from auto_research.units.seats import topology_definitions

    topology = reviewer_only()
    assert [(s.name, s.definition, s.parent, s.human) for s in topology.seats] == [("reviewer", "reviewer", None, True)]
    assert list(topology_definitions(topology)) == ["reviewer"]


# -- what needs the templates and the run's configuration ------------------------------------------

def _checked(data, config=None):
    from auto_research.units.seats import topology_definitions

    return topology_definitions(Topology.model_validate(data), config)


def _seat_refused(data, needle, config=None):
    from auto_research.units.seats import SeatError

    with pytest.raises(SeatError) as info:
        _checked(data, config)
    assert needle in str(info.value), str(info.value)


def _config(**changes):
    from auto_research.env import _orch_config

    return {**_orch_config(), **changes}


def test_an_unknown_definition_is_refused():
    # The two analyst definitions are one since step 6a row S.
    _seat_refused(_topology(_seat("w", definition="analyst_worker")),
                  "seat w: definition: name one of analyst, librarian_io, reviewer")


def test_the_runs_own_unit_is_no_seat():
    _seat_refused(_topology(_seat("watch", definition="overseer")), "seat watch: definition: name one of")


def test_an_unknown_edit_field_is_refused():
    _seat_refused(_topology(_seat("w", edits={"toolkit": ["x"]})), "seat w: toolkit: unknown field")


def test_an_edit_that_does_not_validate_is_refused():
    _seat_refused(_topology(_seat("w", edits={"execution": "yes"})), "seat w: execution:")


def test_an_edited_name_is_refused():
    _seat_refused(_topology(_seat("w", edits={"name": "x"})), "seat w: name: a seat instantiates its definition")


@pytest.mark.parametrize("key", ["max_agents", "max_depth", "max_briefs"])
def test_a_cap_above_the_runs_is_refused(key):
    _seat_refused(_topology(caps={key: 4}), f"topology: caps.{key}: give at most the run's 3",
                  _config(**{key: 3}))


def test_a_cap_at_the_runs_is_a_topology():
    assert list(_checked(_topology(_seat("w"), caps={"max_agents": 3, "max_depth": 3, "max_briefs": 3}),
                         _config(max_agents=3, max_depth=3, max_briefs=3))) == ["root", "w"]


def test_more_seats_than_the_agent_cap_are_refused():
    _seat_refused(_topology(_seat("a"), _seat("b"), caps={"max_agents": 2}), "seat b: max_agents: b would be unit 3")


def test_a_receipt_source_two_seats_would_mint_under_is_refused():
    _seat_refused(_topology(_seat("rev")), "seat rev: source: root mints receipts under rev already")
    _seat_refused(_topology(_seat("w", edits={"source": "rev"})), "seat w: source: root mints receipts under rev already")
    _seat_refused(_topology(_seat("lead", definition="analyst"), _seat("w", edits={"source": "lead"})),
                  "seat w: source: lead mints receipts under lead already")
    _seat_refused(_topology(_seat("a", definition="librarian_io"), _seat("b", definition="librarian_io")),
                  "seat b: source: a mints receipts under lib already")
    assert list(_checked(_topology(_seat("a", definition="librarian_io"),
                                   _seat("b", definition="librarian_io", edits={"source": "lib2"})))) == ["root", "a", "b"]


def test_a_reserved_receipt_source_is_refused():
    _seat_refused(_topology(_seat("w", edits={"source": "input"})), "seat w: source: the run reserves input")


def test_a_grant_cap_above_the_topologys_is_refused():
    grant = {"spawn": ["analyst"], "author_tools": [], "max_agents": 6}
    _seat_refused(_topology(_seat("w", edits={"grant": grant}), caps={"max_agents": 5}),
                  "seat w: max_agents: w's grant asks max_agents 6, above the 5 it may hold")


def test_a_reach_beyond_the_runs_scope_is_refused():
    from auto_research.units.reach import run_scope

    outside = "ar-nowhere"
    assert outside not in run_scope().environments
    _seat_refused(_topology(_seat("w", edits={"reach": {"read": ["runs"], "write": ["own"], "stores": {},
                                                        "network": True, "environments": [outside]}})),
                  "seat w: reach: w (analyst): reach.environments")


def test_a_starting_seats_grant_is_the_humans_not_its_parents():
    """Main's ruling (row T1): the human grants every starting seat, so a seat's grant may be wider than its
    parent's: here the root grants nothing and spawns nothing, its child spawns and authors."""
    from auto_research.schemas.topology import COORDINATOR_EDITS

    data = _topology(_seat("lead", definition="analyst",
                           edits={k: v for k, v in COORDINATOR_EDITS.items() if k != "model"}))
    data["seats"][0]["edits"] = {"grant": {"spawn": [], "author_tools": []}}
    seats = _checked(data)
    assert seats["root"].grant.spawn == ()
    assert seats["lead"].grant.author_tools == ("research_toolkit",)

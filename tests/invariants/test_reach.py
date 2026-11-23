"""Freezes CLAUDE.md §9.3.5 (reach is bounded by the run) and §9.7 (subagents by grant).

Each cell was a strict xfail until Phase 3 step 5 built ``auto_research.units.Run``; each now passes,
unmarked and unchanged in what it asserts, but the reach cell, rewritten by ruling (below). The cells state
the target through the API it implies (``auto_research.units``: ``Grant``, ``UnitDefinition``,
``Run``, ``RunScope``, ``SpawnRefused``), reached only through the helpers below, the one adaptation
point: a definition is a full one (the shipped worker template with the cell's name, reach and grant),
a reach names places (so ``tmp_path`` places nothing), and a run holds its scope beside its caps.

Spawn rights are the GRANT alone (§9.7 "on/off by grant"): a definition with no grant has no spawn
tool, and its ``reach`` holds the places, network and environments. A child's reach lies within the
RUN's scope, not its parent's (§9.3.5, user ruling 2026-11-22, replacing "monotone down the tree":
the reach cell was rewritten to it); its grant names only definitions its parent's grant names and may
only lower the caps. The caps belong to the RUN (§9.7): ``Run(max_agents=, max_depth=, scope=)``;
``max_agents`` counts every unit instance the run creates, the starting unit included
(``max_agents=2`` admits one child), and ``max_depth`` counts generations from the starting unit
(depth 0); every unit of one run shares the count, and a second run counts afresh. The cells keep
each refusal beside its accepted counterpart.
"""

from __future__ import annotations

import importlib
import itertools

import pytest
import yaml


def _units():
    """The step-5 module (one adaptation point for a renamed symbol)."""
    return importlib.import_module("auto_research.units")


#: The run's scope every cell's run holds (``units.RunScope``): two read places, ``own`` written, two
#: environments; the network as the cell asks.
SCOPE = {"read": frozenset({"toolkits", "papers"}), "write": frozenset({"own"}),
         "environments": frozenset({"demo", "other"})}

#: Call ids: each spawn its own call (an instance is ``<parent>/<call>``).
_CALLS = itertools.count()


def _reach(tmp_path, **over):
    """A reach (a definition's, by place name): one read place, nothing written, no network, one
    environment; narrower than :data:`SCOPE` in every field."""
    base = {"read": ("toolkits",), "write": (), "stores": {}, "network": False, "environments": ("demo",)}
    return {**base, **over}


def _definition(name, reach, grant=None):
    """A full definition ``name`` holding ``reach`` and ``grant`` (``None``: no grant): the shipped
    worker template with those three replaced and its tool sets cut to ``read_file`` (a reach without
    network holds no network tool set, as the loader requires), validated by the definition model."""
    from auto_research.config_paths import repo_config_dir

    units = _units()
    template = yaml.safe_load((repo_config_dir() / "units" / "analyst_worker.yaml").read_text(encoding="utf-8"))
    return units.UnitDefinition.model_validate(
        {**template, "name": name, "reach": reach, "tool_sets": ["read_file"],  # no network tool: reach may lack it
         "grant": None if grant is None else grant.model_dump(mode="json")})


def _run(*, max_agents=3, max_depth=2, network=True):
    """A run holding the caps every unit of it shares, and :data:`SCOPE` (``network``: whether the
    run allows the network)."""
    units = _units()
    return units.Run(max_agents=max_agents, max_depth=max_depth, scope=units.RunScope(network=network, **SCOPE))


def _parent(tmp_path, *, children=("child", "grandchild"), **caps):
    """A unit definition granted ``children`` (``caps``: a grant's own ``max_agents``, ``max_depth``)."""
    return _definition("parent", _reach(tmp_path), _units().Grant(children=children, **caps))


def _child(parent, name="child", grant=None, **reach):
    """A definition holding the parent's reach with ``reach`` replaced (nothing by default)."""
    return _definition(name, {**parent.reach.model_dump(mode="json"), **reach}, grant)


def _start(run, definition):
    """The run's starting unit (depth 0, the first instance of the count)."""
    return run.start(definition, instance=definition.name)


def _spawn(run, parent_unit, definition):
    """``definition`` spawned by ``parent_unit`` inside ``run``, by a call of its own: a unit, or ``SpawnRefused``."""
    return run.spawn(parent_unit, definition, call=f"call{next(_CALLS)}")


def _wider(tmp_path, field):
    """The reach field ``field`` asking for more than ``_reach`` holds, within :data:`SCOPE` (and the network
    a run allows)."""
    return {"network": {"network": True},
            "environments": {"environments": ("demo", "other")},
            "read": {"read": ("toolkits", "papers")},
            "write": {"write": ("own",)}}[field]


def _beyond(field):
    """The reach field ``field`` asking for more than the run holds: past :data:`SCOPE`, or the network a run
    without it."""
    return {"network": {"network": True},
            "environments": {"environments": ("demo", "elsewhere")},
            "read": {"read": ("toolkits", "runs")},
            "write": {"write": ("run",)}}[field]


@pytest.mark.parametrize("field", ["network", "environments", "read", "write"])
def test_a_child_asking_for_more_reach_than_the_run_holds_is_refused_at_spawn(field, tmp_path):
    # §9.3.5 (ruling 2026-11-22) a spawned unit's filesystem reach, network and environments lie within the
    # run's global scope, not its parent's
    units = _units()
    parent = _parent(tmp_path)
    closed = _run(network=False)  # a run allowing no network: the network's "beyond"
    beyond = _definition("child", _reach(tmp_path, **_beyond(field)))
    with pytest.raises(units.SpawnRefused, match=rf"^reach: .*reach\.{field}"):
        _spawn(closed, _start(closed, parent), beyond)
    # The accepted counterpart: a child asking for more than its parent holds, within the run's scope, spawns.
    run = _run()
    wider = _definition("child", _reach(tmp_path, **_wider(tmp_path, field)))
    assert wider.reach != parent.reach
    assert _spawn(run, _start(run, parent), wider).definition.name == "child"


@pytest.mark.parametrize("cap", ["max_agents", "max_depth"])
def test_a_grant_asking_for_larger_budgets_than_the_run_holds_is_refused_at_spawn(cap, tmp_path):
    # §9.3.5 a child's budgets are a subset of its parent's; §9.7 a grant sets lower caps, never higher
    units = _units()
    parent = _parent(tmp_path)
    run = _run(max_agents=3, max_depth=3)
    top = _start(run, parent)
    held = {"max_agents": 3, "max_depth": 3}[cap]
    greedy = units.Grant(children=("grandchild",), **{cap: held + 1})
    with pytest.raises(units.SpawnRefused, match=cap):
        _spawn(run, top, _child(parent, grant=greedy))
    # The accepted counterpart: a grant with a lower cap spawns.
    modest = units.Grant(children=("grandchild",), **{cap: held - 1})
    assert _spawn(run, top, _child(parent, grant=modest)).definition.name == "child"


def test_a_child_cannot_be_granted_a_definition_its_parent_may_not_spawn(tmp_path):
    # §9.3.5 a child's spawn rights are a subset of its parent's
    units = _units()
    parent = _parent(tmp_path, children=("child", "grandchild"))
    run = _run()
    top = _start(run, parent)
    beyond = units.Grant(children=("sibling",))  # the parent's grant does not name it
    with pytest.raises(units.SpawnRefused, match="grant"):
        _spawn(run, top, _child(parent, grant=beyond))
    # The accepted counterpart: a grant naming a definition the parent may spawn.
    within = units.Grant(children=("grandchild",))
    assert _spawn(run, top, _child(parent, grant=within)).definition.name == "child"


def test_a_unit_without_a_grant_has_no_spawn_right(tmp_path):
    # §9.7 on/off by grant: a definition with no grant spawns nothing
    units = _units()
    granted = _parent(tmp_path)
    ungranted = _definition("parent", _reach(tmp_path))
    run = _run()
    with pytest.raises(units.SpawnRefused, match="grant"):
        _spawn(run, _start(run, ungranted), _child(granted))
    # The accepted counterpart: the same child spawns under a definition that grants it.
    other = _run()
    assert _spawn(other, _start(other, granted), _child(granted)).definition.name == "child"


def test_a_definition_the_grant_does_not_name_is_refused_no_general_purpose_child(tmp_path):
    # §9.7 a grant names the definitions a unit may spawn; there is no general-purpose child
    units = _units()
    parent = _parent(tmp_path)
    run = _run()
    top = _start(run, parent)
    with pytest.raises(units.SpawnRefused, match="grant"):
        _spawn(run, top, _child(parent, name="stranger"))
    assert _spawn(run, top, _child(parent)).definition.name == "child"  # the named definition spawns


def test_the_agent_count_is_run_wide_counts_the_starting_unit_and_refuses_the_spawn_past_it(tmp_path):
    # §9.7 max_agents counts every unit instance the run creates, the starting unit included
    units = _units()
    parent = _parent(tmp_path)
    run = _run(max_agents=3, max_depth=2)  # the parent, a child and one more
    top = _start(run, parent)
    child = _spawn(run, top, _child(parent, grant=units.Grant(children=("grandchild",))))
    # A descendant's spawn draws on the same count as its parent's.
    assert _spawn(run, child, _child(parent, name="grandchild")).definition.name == "grandchild"
    with pytest.raises(units.SpawnRefused, match="max_agents"):
        _spawn(run, top, _child(parent))
    # The accepted counterpart: another run counts afresh.
    other = _run(max_agents=3, max_depth=2)
    assert _spawn(other, _start(other, parent), _child(parent)).definition.name == "child"


def test_the_depth_cap_refuses_a_grandchild_past_it(tmp_path):
    # §9.7 max_depth counts generations from the starting unit; a child spawns only if its own definition grants it
    units = _units()

    def tree(max_depth):
        parent = _parent(tmp_path)
        run = _run(max_agents=3, max_depth=max_depth)
        # The child's own definition grants a grandchild: only the depth cap can refuse it.
        child = _spawn(run, _start(run, parent), _child(parent, grant=units.Grant(children=("grandchild",))))
        return run, child, _child(parent, name="grandchild")

    run, child, grandchild = tree(max_depth=1)
    with pytest.raises(units.SpawnRefused, match="max_depth"):
        _spawn(run, child, grandchild)
    # The accepted counterpart: one more level of depth lets the same grandchild spawn.
    run, child, grandchild = tree(max_depth=2)
    assert _spawn(run, child, grandchild).definition.name == "grandchild"

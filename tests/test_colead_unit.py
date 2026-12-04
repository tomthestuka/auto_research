"""Row C1 (module unit_repl; user correction and main's rulings, 2026-12-04): the co-lead is a regular MTA unit that
serves as a pipeline member, never a node of the topology. A run-only template (`colead`), its door, its driver, the
jail and its verdict through its own `turn_end`; one instance per coding link (`<holder>_l<n>_colead`, its seat file
written at the link's open, the holder its parent), each submission's review a keyed turn `review/<k>` whose reach
place `submission` is that submission's worktree, read-only. It executes (REPL and shell, no network, its own CI
store), declares no toolkit tool (its calls would stamp an uncommitted tree: everything it runs is navigation),
counts in no cap and is listed by no `list_peers`. `ReadOnlyToolProvider` loses `list_dir` altogether. The E1 rule
"an executing unit names at least one toolkit" is keyed on the reach: unless its reach reads `submission`."""

from __future__ import annotations

import asyncio

import pytest
import yaml

from auto_research.units import DefinitionError, load_definitions
from tests.test_unit_definitions import _copy_units

C1 = pytest.mark.xfail(strict=True, reason="row C1 (module unit_repl): the co-lead is not a unit yet")


@C1
def test_the_colead_is_a_run_only_executing_template_reading_the_submission():
    from auto_research.units.definitions import RUN_ONLY_DEFINITIONS

    colead = load_definitions()["colead"]
    assert "colead" in RUN_ONLY_DEFINITIONS
    assert colead.model == "analyst_colead" and colead.execution and list(colead.toolkits) == []
    assert "submission" in colead.reach.read and dict(colead.reach.stores) == {} and colead.reach.network is False
    assert colead.grant is None


@C1
def test_an_executing_unit_without_a_toolkit_loads_only_when_its_reach_reads_the_submission(tmp_path):
    """The E1 rule keyed on the reach, never the role (main's ruling)."""
    folder = _copy_units(tmp_path)
    path = folder / "analyst.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data.update(toolkits=[])
    data["reach"].update(read=["submission"], stores={})
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    load_definitions(folder)  # loads: its code is the submission's, run as navigation
    data["reach"]["read"] = ["runs"]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(DefinitionError, match="toolkits"):
        load_definitions(folder)


@C1
def test_the_read_only_provider_lists_no_folder(tmp_path):
    import inspect

    from auto_research.agents.react import ReadOnlyToolProvider

    assert "list_dir" not in inspect.signature(ReadOnlyToolProvider).parameters
    provider = ReadOnlyToolProvider(roots=[tmp_path])
    assert "list_dir" not in {d["name"] for d in provider.tool_definitions()}


@C1
def test_a_links_review_is_a_keyed_turn_of_the_links_colead_unit_under_its_holder(tmp_path):
    """Through the oracle's production wiring: the link's co-lead is an instance whose parent is the holder, opened
    at the link's open; each review a keyed `review/<k>` turn whose reach binds the submission's worktree; it is in
    no cap's count and in no `list_peers`."""
    from tests.invariants.drivers import run_chain

    chain = asyncio.run(run_chain(tmp_path, passing=True, approved=True))
    rows = chain.run.ledger_events()
    spawned = [r["data"] for r in rows if r.get("event") == "unit.spawn"
               and str(r.get("data", {}).get("definition")) == "colead"]
    assert len(spawned) == 1, spawned
    instance = spawned[0]["instance"]
    assert spawned[0]["parent"] == "analyst_lead", spawned  # the holder (the drivers' lead seat)
    starts = [r["data"] for r in rows if r.get("event") == "unit.turn.start" and r.get("actor") == instance]
    assert starts and all(str(s.get("key", "")).startswith("review/") for s in starts), starts
    assert all(s.get("reach", {}).get("submission") for s in starts), starts
    ends = [r["data"] for r in rows if r.get("event") == "unit.turn.end" and r.get("actor") == instance]
    assert ends and ends[-1].get("outcome") == "filed", ends
    peers = [r for r in rows if r.get("event") == "channel.list_peers"]
    assert all(instance not in str(r.get("data")) for r in peers)

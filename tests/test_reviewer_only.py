"""A second topology launched from code (step 6a row X): the reviewer alone, and a unit with no spawn list.

Slow: production's ``run_research`` on the spawn tests' scripted run (``tests/test_spawn.py``: the fixture
toolkit, the provider network scripted, the literature, web and download networks faked), launched with
a topology built in code, with the launch's checks that read seats run as production registers them
(:data:`SEAT_CHECKS`, ``preflight.build_default_preflight``):

- ``schemas.topology.reviewer_only()``, the reviewer holding the coding pipeline grant as a seat edit (the
  topology experiment's arm R): the reviewer builds its team by ``spawn`` (a librarian, then an executing
  analyst handed the pipeline grant within its own), each report reaches its inbox, it cites the
  analyst's receipt in the report it files, and the human's ``done`` ends the run;
- a reviewer whose grant lists nothing to spawn, with a starting analyst under it (main's ruling, row 6a
  X: ``rebrief`` and ``regrant`` follow having children, ``spawn`` the grant): it re-briefs its child,
  which files, and ``spawn`` is no tool of its.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
import yaml

from tests.test_spawn import _human_report, _ledger, _research_run
from tests.doubles import DoneConnector

#: The launch checks that read the starting seats (``units.definitions.launch_definitions``) or the run's
#: toolkits, run by these tests as production registers them; the rest need servers or paid calls.
SEAT_CHECKS = ("database_health", "author_reviewer_decorrelation", "unit_definitions", "reach_excludes_repo",
               "reach_excludes_other_toolkits", "toolkit_grants")


def test_a_unit_with_children_keeps_rebrief_and_regrant_a_regrant_withdrew():
    """Main's ruling (row 6a X): ``spawn`` follows the grant, ``rebrief`` and ``regrant`` having children. A
    regrant emptying a unit's spawn list records all three withdrawn (the grant's own list, replayed alike
    on a resume); a call is refused by it for ``spawn`` always and for ``rebrief`` and ``regrant`` only while
    the unit has no children (review 6a X F1: read at the call, so a resume agrees with the live run)."""
    from types import SimpleNamespace

    from auto_research.schemas.unit import Grant
    from auto_research.units import Run, RunScope, SpawnRefused
    from auto_research.units.spawn import Child, Spawner, withdrawn_names

    withdrawn = withdrawn_names(Grant(spawn=["analyst"]), Grant())
    assert withdrawn == ["spawn", "regrant", "rebrief", "stop"] and withdrawn_names(Grant(), Grant(spawn=["analyst"])) == []
    spawner = Spawner(Run(max_agents=20, max_depth=5, scope=RunScope(
        read=frozenset(), write=frozenset(), network=True, environments=frozenset())), context=None)
    spawner.units["lead"] = SimpleNamespace(withdrawn=dict.fromkeys(withdrawn, "reviewer"))
    for tool in withdrawn:
        with pytest.raises(SpawnRefused, match=f"{tool} was withdrawn by reviewer"):
            spawner._not_withdrawn("lead", tool)
    spawner.children["worker"] = Child(instance="worker", parent="lead", definition="analyst", source="worker")
    assert spawner.has_children("lead") and not spawner.has_children("worker")
    spawner._not_withdrawn("lead", "rebrief")
    spawner._not_withdrawn("lead", "regrant")
    with pytest.raises(SpawnRefused, match="spawn was withdrawn by reviewer"):
        spawner._not_withdrawn("lead", "spawn")


def test_a_grant_a_unit_gives_offers_no_empty_choice():
    """Review 6a X F3: a unit whose own grant lists nothing to spawn (a parent with children only) is
    declared ``regrant`` with no ``spawn`` property, never an empty ``enum``."""
    from auto_research.agents.react import regrant_tool_def

    def enums(node):
        if isinstance(node, dict):
            if "enum" in node:
                yield node["enum"]
            for value in node.values():
                yield from enums(value)
        elif isinstance(node, list):
            for value in node:
                yield from enums(value)

    bare = regrant_tool_def((), ())["input_schema"]["properties"]["grant"]["properties"]
    assert "spawn" not in bare and "author_tools" not in bare and set(bare) == {"max_agents", "max_depth"}
    full = regrant_tool_def(("analyst",), ("research_toolkit",))["input_schema"]["properties"]["grant"]["properties"]
    assert full["spawn"]["items"]["enum"] == ["analyst"] and full["author_tools"]["items"]["enum"] == ["research_toolkit"]
    assert [] not in list(enums(regrant_tool_def((), ())))


def _seat_preflight(monkeypatch) -> None:
    async def checks(*, human_handler=None, monitor=None):
        from auto_research.preflight import Preflight, build_default_preflight

        full, kept = build_default_preflight(), Preflight()
        missing = set(SEAT_CHECKS) - set(full.names())
        assert not missing, f"production no longer registers {sorted(missing)}"
        for name, check in full._checks:
            if name in SEAT_CHECKS:
                kept.register(name, check)
        await kept.run_checklist(monitor=monitor)

    monkeypatch.setattr("auto_research.graph.runtime.run_preflight", checks)


async def _run(topology, reviewer_net, run_id, tmp_path, human):
    """``run_research`` on ``topology``, its reviewer seat stood in on ``reviewer_net`` (each seat names its
    definition's model role, so the unit stood in keeps the model it was built on)."""
    from auto_research import run_research
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.models.types import ModelHandle, RoleModelConfig
    from auto_research.schemas import ResearchRequest
    from tests.invariants.drivers import QUESTION
    from tests.seats import stand_in

    reviewer = ReviewerAgent(model=ModelHandle(
        role="reviewer", provider=reviewer_net,
        config=RoleModelConfig(name="fake", provider="openai", model="fake")))
    with pytest.MonkeyPatch.context() as patch:
        stand_in(patch, reviewer=reviewer)
        return await run_research(ResearchRequest(question=QUESTION), topology=topology, chatter=10, run_id=run_id,
                                  monitor_jsonl=tmp_path / "monitor.jsonl", report_formats=[], human_handler=human)


def _your_turn(sent) -> str:
    """The root's ``your_turn`` instruction on a model call (``ReviewerAgent.route_turn``'s task payload)."""
    for message in sent.messages:
        content = getattr(message, "content", None)
        if getattr(message, "role", None) == "user" and isinstance(content, str) and '"your_turn"' in content:
            return json.loads(content)["your_turn"]
    raise AssertionError("no route-turn payload on the call")


def _reviewer_grant(**fields):
    from auto_research.units.definitions import definition_of

    return {**definition_of("reviewer").grant.model_dump(mode="json"), **fields}


@pytest.mark.slow
def test_a_reviewer_alone_builds_its_team_by_spawn_and_files_to_the_human(tmp_path, monkeypatch):
    from auto_research.schemas.topology import reviewer_only
    from tests.fixtures.store_records import RECORD as STORE_RECORD
    from tests.fixtures.toolkit import TOOLKIT_NAME
    from tests.invariants.drivers import CLAIM, QUESTION, handles_in, handles_shown, report_content, tool_named

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    _seat_preflight(monkeypatch)
    # Arm R of the topology experiment: one seat, the reviewer holding the coding pipeline grant (a seat
    # edit), so it may hand the pipeline to a child within its own grant.
    (seat,) = reviewer_only().seats
    topology = reviewer_only().model_copy(update={"seats": (seat.model_copy(update={"edits": {
        "model": "reviewer", "grant": _reviewer_grant(author_tools=[TOOLKIT_NAME])}}),)})
    worker = "band_worker"
    seen: list[str] = []

    first: list = []

    def opening(sent):
        first.append(sent)
        return ("spawn", {"definition": "librarian_io", "name": "papers", "brief": "Find the paper on band ratios."})

    def cite(sent):
        seen.append(sent.user_text())
        ratio = handles_in(sent.user_text(), worker, "r")[0]
        return ("write_report", {"content": _human_report(f"The band ratio is {{{{{ratio}#/ratio}}}}.")})

    reviewer_net.load([
        opening,
        ("wait_for_reply", {"timeout_s": 120}),
        ("spawn", {"definition": "analyst", "name": worker, "grant": {"author_tools": [TOOLKIT_NAME]},
                   "brief": f"Run the band position-angle summary on {product} and report the band ratio."}),
        ("wait_for_reply", {"timeout_s": 120}),
        cite,
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        ("search_literature", {"source": "arxiv", "query": QUESTION}), ("read_paper", {"hit": 1}),
        lambda sent: ("write_report", {"content": report_content(
            "librarian", claim=CLAIM, support=handles_shown(sent, "papers", "p")[-1:])}),
        ("turn_end", {"summary": "filed"}),
        lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(STORE_RECORD)}),
        lambda sent: ("write_report", {"content": report_content(
            "worker", claim=f"The band ratio is {{{{{handles_shown(sent, worker, 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])

    result = asyncio.run(asyncio.wait_for(_run(topology, reviewer_net, run_id, tmp_path, DoneConnector()),
                                          timeout=300))

    assert not reviewer_net.errors and not child_net.errors
    assert not reviewer_net.script and not child_net.script, "every scripted call was made"
    # Row 6a P: its turn names the channel tools it holds, spawn among them.
    assert "spawn starts a new one" in _your_turn(first[0]) and "spawn" in first[0].tools
    rows = _ledger(tmp_path)
    # The launch's seat checks ran over the one seat and passed.
    assert {r["data"]["check"] for r in rows if r["event"].startswith("preflight.") and r["data"].get("ok")} \
        == set(SEAT_CHECKS)
    (start,) = [r["data"] for r in rows if r["event"] == "run.start"]
    assert start["topology"]["name"] == "reviewer_only" and [s["name"] for s in start["topology"]["seats"]] == ["reviewer"]
    opened = {r["actor"]: r["data"] for r in rows if r["event"] == "unit.spawn"}
    assert set(opened) == {"reviewer", "papers", worker}
    assert opened["papers"]["parent"] == opened[worker]["parent"] == "reviewer" and not opened["reviewer"].get("call")
    # The child holds the pipeline grant its parent handed it, within the parent's own.
    seat_file = next(r["data"]["path"] for r in rows if r["event"] == "unit.seat" and r["actor"] == worker)
    assert yaml.safe_load(Path(seat_file).read_text())["grant"]["author_tools"] == [TOOLKIT_NAME]
    reports = {r["data"]["instance"]: r["data"] for r in rows if r["event"] == "spawn.report"}
    assert set(reports) == {"papers", worker} and all(d["filed"] and d["parent"] == "reviewer" for d in reports.values())
    assert reports["papers"]["handles"] and reports[worker]["handles"]
    assert "[Report from papers]" in seen[0] and f"[Report from {worker}]" in seen[0]
    # The root's report cites the analyst's receipt; the human's "done" ends the run.
    assert reports[worker]["handles"][0] in " ".join(result.verdict.key_findings)
    assert [r["event"] for r in rows if r["event"].startswith("run.human.")] == ["run.human.sent", "run.human.done"]
    assert [r for r in rows if r["event"] == "run.finish"]


@pytest.mark.slow
def test_a_unit_with_an_empty_spawn_list_rebriefs_its_starting_child_and_is_refused_spawn(tmp_path, monkeypatch):
    """Main's ruling (row 6a X): ``rebrief`` and ``regrant`` follow having children (a starting seat under
    the unit included), ``spawn`` alone its grant. The reviewer's grant lists nothing to spawn; it holds
    ``rebrief`` and ``regrant`` from its first turn, reads the rebrief guidance and no spawn guidance, its
    ``spawn`` is answered as no tool of its, and its re-brief reaches the child, whose report it reads."""
    from auto_research.schemas.topology import SeatSpec, Topology
    from tests.invariants.drivers import CLAIM, report_content

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    _seat_preflight(monkeypatch)
    child = "counter"
    topology = Topology(name="no_spawn", seats=(
        SeatSpec(name="reviewer", definition="reviewer", human=True,
                 edits={"model": "reviewer", "grant": _reviewer_grant(spawn=[])}),
        SeatSpec(name=child, definition="analyst", parent="reviewer"),
    ))
    first: list = []
    refused: list[str] = []

    def opening(sent):
        first.append(sent)
        return ("spawn", {"definition": "analyst", "name": "extra", "brief": "Count the rows."})

    def rebrief(sent):
        refused.append(sent.results_text())
        return ("rebrief", {"child": child, "brief": f"Say how many rows {product} holds."})

    reviewer_net.load([
        opening, rebrief, ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": _human_report(CLAIM)}), ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([("write_report", {"content": report_content("worker", claim=CLAIM)}),
                    ("turn_end", {"summary": "filed"})])

    result = asyncio.run(asyncio.wait_for(_run(topology, reviewer_net, run_id, tmp_path, DoneConnector()),
                                          timeout=300))

    assert result.verdict.title and not reviewer_net.errors and not child_net.errors and not child_net.script
    tools = set(first[0].tools)
    assert {"rebrief", "regrant"} <= tools and "spawn" not in tools, sorted(tools)
    system = first[0].text()  # the system prompt it read, and its task
    assert "**Your child units: `rebrief`.**" in system and "**A formal task: `spawn`.**" not in system
    assert "spawn" in refused[0] and "no such tool" in refused[0]
    # Row 6a P: its turn and its tools' descriptions name only the tools it holds: rebrief, never spawn;
    # read_file names the PDF reader it holds (read_paper).
    turn = _your_turn(first[0])
    assert "rebrief hands one its next brief" in turn and "spawn" not in turn, turn
    described = {d["name"]: d for d in first[0].definitions}
    # Each whole definition, nested descriptions included, without its absolute paths (read_file's and
    # list_dir's name the test's folders, whose names hold the word).
    assert not [name for name, d in described.items()
                if "spawn" in re.sub(r"/[^\s,\"]+", "", json.dumps(d))], sorted(described)
    assert "read_paper" in described["read_file"]["description"]
    assert "open_paper" not in described["read_file"]["description"]
    rows = _ledger(tmp_path)
    assert not [r for r in rows if r["event"] == "unit.spawn" and r["actor"] == "extra"]
    (report,) = [r["data"] for r in rows if r["event"] == "spawn.report"]
    assert report["instance"] == child and report["filed"] and report["key"] == "brief/1"

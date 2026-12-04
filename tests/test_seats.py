"""One config file per seat (CLAUDE.md §9.4, ruling 2026-11-22) and the coding pipeline's target
(§9.7 kind B: ``grant.author_tools: [<toolkit>]``, row K6).

Through production's entry points: the seat wiring ``run_research`` and the invariant drivers take
(``graph.runtime.wire_seat_files``, inside ``wire_seats``), the unit's fresh turn
(``units.unit.Unit.run_turn``), the analysis pass production builds (``graph.runtime.default_consensus``)
and the launch itself (``run_research(seats=...)``). The seats are the real role classes on a model
that is never called (the network lies outside the code under test).

Tiers: quick, but the two-toolkit launch, which starts the workers' jailed shell servers (``slow``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json

import pytest

#: The definitions every shipped template may spawn (its grant's ``spawn``).
_SPAWN = ["analyst", "librarian_io", "reviewer"]


def _authors(*toolkits):
    """A seat edit setting the grant to spawn what the templates spawn and author into ``toolkits``."""
    return {"grant": {"spawn": list(_SPAWN), "author_tools": list(toolkits)}}

import yaml

from auto_research.monitor import RunMonitor
from auto_research.units.seats import SeatError, seats_dir
from tests.seats import no_call_lead
from tests.doubles import NoCallModel
from tests.test_toolkits_per_unit import configure, two_toolkits  # noqa: F401 — the two-toolkit fixtures


def _units(workers: int = 2) -> dict:
    from auto_research.agents.roles import AnalystAgent, AnalystAgent, LibrarianIOAgent, ReviewerAgent
    from auto_research.storage import Storage

    units = {"reviewer": ReviewerAgent(model=NoCallModel()),
             "librarian_io": LibrarianIOAgent(storage=Storage(), model=NoCallModel()),
             "analyst_lead": AnalystAgent(model=NoCallModel())}
    units.update({f"analyst_worker_{i}": AnalystAgent(model=NoCallModel())
                  for i in range(workers)})
    return units


def _seat_topology(units: dict, edits: dict | None = None):
    """The topology of ``units`` (step 6a row S): the reviewer the root, the librarian and the coordinating
    analyst ``analyst_lead`` (its seat edits, the default topology's but its model) under it, each worker
    under the coordinator; ``edits`` added to each seat's, by instance."""
    from auto_research.schemas.topology import COORDINATOR_EDITS, SeatSpec, Topology

    edits = edits or {}
    coordinator = {k: v for k, v in COORDINATOR_EDITS.items() if k != "model"}
    seats = []
    for name in units:
        if name == "reviewer":
            seats.append(SeatSpec(name=name, definition="reviewer", human=True, edits=edits.get(name, {})))
        elif name == "librarian_io":
            seats.append(SeatSpec(name=name, definition="librarian_io", parent="reviewer", edits=edits.get(name, {})))
        elif name == "analyst_lead":
            seats.append(SeatSpec(name=name, definition="analyst", parent="reviewer",
                                  edits={**coordinator, **edits.get(name, {})}))
        else:
            seats.append(SeatSpec(name=name, definition="analyst", parent="analyst_lead", edits=edits.get(name, {})))
    return Topology(name="seats", seats=tuple(seats))


def _wire(run_id: str, units: dict, monitor: RunMonitor, *, edits: dict | None = None, resume: bool = False):
    from auto_research.graph.runtime import wire_seat_files

    return asyncio.run(wire_seat_files(run_id, _seat_topology(units, edits), units, monitor=monitor, resume=resume))


def _seat_lines(ledger) -> list[dict]:
    lines = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line]
    return [line for line in lines if line["event"] == "unit.seat"]


def test_each_seat_runs_from_its_own_file_seeded_from_its_definition_and_edits(tmp_path):
    ledger = tmp_path / "monitor.jsonl"
    units = _units()
    seats = _wire("r1", units, RunMonitor(chatter=1, jsonl_path=ledger, run_id="r1"),
                  edits={"analyst_worker_1": {"caps": {"react_loop": "librarian_react_loop_cap"}}})

    folder = seats_dir("r1")
    assert sorted(p.name for p in folder.glob("*.yaml")) == sorted(f"{name}.yaml" for name in units)
    for name, unit in units.items():
        written = yaml.safe_load((folder / f"{name}.yaml").read_text(encoding="utf-8"))
        assert unit.seat is seats[name] and unit.definition == seats[name].definition
        assert written == unit.definition.model_dump(mode="json")
        assert written["name"] == type(unit).definition_name  # a seat instantiates its definition
    assert units["analyst_worker_1"].definition.caps.react_loop == "librarian_react_loop_cap"
    assert units["analyst_worker_0"].definition.caps.react_loop == "react_loop_cap"
    # Each file's hash is on the ledger, and it is the hash of the file's bytes.
    lines = {line["data"]["instance"]: line for line in _seat_lines(ledger)}
    assert set(lines) == set(units)
    for name, line in lines.items():
        assert line["data"]["sha256"] == hashlib.sha256((folder / f"{name}.yaml").read_bytes()).hexdigest()
        assert line["data"]["how"] == "seeded" and line["data"]["definition"] == type(units[name]).definition_name


def test_a_seat_whose_file_names_another_model_role_and_prompt_runs_on_them(tmp_path):
    """The file's model role and prompt are what the seat runs on: that role's first member (§6) and
    that prompt file after the conventions; its sibling keeps its own."""
    from auto_research.agents.prompts import load_prompt
    from auto_research.agents.roles import _model_label
    from auto_research.models import resolve

    units = _units()
    _wire("r7", units, RunMonitor(chatter=1, jsonl_path=tmp_path / "m.jsonl", run_id="r7"),
          edits={"analyst_worker_1": {"model": "reviewer", "prompt": "reviewer.md"}})
    edited, kept = units["analyst_worker_1"], units["analyst_worker_0"]
    assert _model_label(edited.model) == _model_label(resolve("reviewer").handles[0])
    assert edited.prompt == load_prompt("reviewer") != kept.prompt
    assert isinstance(kept.model, NoCallModel)


@pytest.mark.parametrize("edits, says", [
    ({"analyst_worker_0": {"tool_kits": []}}, "seat analyst_worker_0: tool_kits: unknown field"),
    ({"reviewer": {"name": "analyst_lead"}}, "seat reviewer: name: a seat instantiates its definition"),
    ({"analyst_worker_0": {"execution": "yes"}}, "seat analyst_worker_0: execution:"),
    ({"analyst_worker_0": {"toolkits": ["no_such_toolkit"]}}, "seat analyst_worker_0: toolkits: unknown name 'no_such_toolkit'"),
    ({"analyst_lead": _authors("no_such_toolkit")}, "seat analyst_lead: grant.author_tools: unknown name 'no_such_toolkit'"),
    ({"reviewer": {"report": "analyst_report"}}, "its report 'analyst_report' is not one the ReviewerAgent files"),
])
def test_a_seat_edit_that_does_not_name_a_seat_field_or_resolving_value_is_refused(tmp_path, edits, says):
    with pytest.raises(Exception, match=None) as refused:
        _wire("r2", _units(), RunMonitor(chatter=1, jsonl_path=tmp_path / "m.jsonl", run_id="r2"), edits=edits)
    assert says in str(refused.value)


def test_a_definition_naming_an_undeclared_pipeline_target_fails_its_load(tmp_path):
    from auto_research.config_paths import repo_config_dir
    from auto_research.units.definitions import DefinitionError, load_definition

    path = tmp_path / "analyst.yaml"
    data = yaml.safe_load((repo_config_dir() / "units" / "analyst.yaml").read_text(encoding="utf-8"))
    data["grant"]["author_tools"] = ["elsewhere"]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(DefinitionError, match="grant.author_tools: unknown name 'elsewhere'"):
        load_definition(path)
    data["grant"]["author_tools"] = True  # a list of toolkit names
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(DefinitionError, match="author_tools"):
        load_definition(path)


def test_a_resume_reads_its_seat_files_and_refuses_a_file_changed_outside_the_runtime(tmp_path):
    ledger = tmp_path / "monitor.jsonl"
    first = _wire("r3", _units(), RunMonitor(chatter=1, jsonl_path=ledger, run_id="r3"),
                  edits={"analyst_worker_1": {"caps": {"react_loop": "librarian_react_loop_cap"}}})

    # A resume reads the files as the launch wrote them: the edit holds without being given again.
    units = _units()
    again = _wire("r3", units, RunMonitor(chatter=1, jsonl_path=ledger, run_id="r3"), resume=True)
    assert units["analyst_worker_1"].definition.caps.react_loop == "librarian_react_loop_cap"
    assert {n: s.sha256 for n, s in again.items()} == {n: s.sha256 for n, s in first.items()}
    assert [line["data"]["how"] for line in _seat_lines(ledger)].count("read") == len(units)


    path = seats_dir("r3") / "analyst_worker_0.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("react_loop_cap", "librarian_react_loop_cap"),
                    encoding="utf-8")
    with pytest.raises(SeatError, match="changed outside the runtime"):
        _wire("r3", _units(), RunMonitor(chatter=1, jsonl_path=ledger, run_id="r3"), resume=True)


@pytest.mark.parametrize("ledger", [None, "other"])
def test_a_resume_checks_its_seat_files_against_the_runs_own_record_whatever_its_ledger(tmp_path, ledger):
    """The hashes live in the run's seat record beside its checkpoint, not only on a ledger a caller may
    not keep (``monitor_jsonl=None``) or may point elsewhere on the resume (review P1, P1b)."""
    from auto_research.units.seats import record_path

    _wire("r8", _units(), RunMonitor(chatter=1, jsonl_path=None if ledger is None else tmp_path / "a.jsonl",
                                     run_id="r8"))
    path = seats_dir("r8") / "analyst_worker_0.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("react_loop: react_loop_cap",
                                                             "react_loop: librarian_react_loop_cap"), encoding="utf-8")
    resumed = RunMonitor(chatter=1, jsonl_path=None if ledger is None else tmp_path / "b.jsonl", run_id="r8")
    with pytest.raises(SeatError, match="changed outside the runtime"):
        _wire("r8", _units(), resumed, resume=True)
    # A seat the record holds no hash for is refused too, as is a record that is gone.
    record = record_path("r8")
    hashes = json.loads(record.read_text(encoding="utf-8"))
    del hashes["analyst_worker_0"]
    record.write_text(json.dumps(hashes), encoding="utf-8")
    with pytest.raises(SeatError, match="no recorded hash for seat"):
        _wire("r8", _units(), resumed, resume=True)
    record.unlink()
    with pytest.raises(SeatError, match="seat record cannot be read"):
        _wire("r8", _units(), resumed, resume=True)


def test_a_unit_object_reused_in_a_new_run_seeds_from_its_template(tmp_path):
    """Review P6: the next run's seat is the template's, not the edit an earlier run gave the object."""
    units = _units(1)
    _wire("r10a", units, RunMonitor(chatter=1, jsonl_path=None, run_id="r10a"),
          edits={"analyst_worker_0": {"caps": {"react_loop": "librarian_react_loop_cap"}}})
    seats = _wire("r10b", units, RunMonitor(chatter=1, jsonl_path=None, run_id="r10b"))
    assert seats["analyst_worker_0"].definition.caps.react_loop == "react_loop_cap"
    assert units["analyst_worker_0"].definition.caps.react_loop == "react_loop_cap"


def test_a_fresh_turn_refuses_a_seat_file_changed_outside_the_runtime(tmp_path):
    """A seat re-reads its file at each fresh turn and verifies it against the hash it holds (§9.4):
    a hand edit is refused before any model call. The runtime's own writes and the re-wiring they need
    are step 5's."""
    from auto_research.units.unit import TurnTask

    units = _units(workers=1)
    _wire("r4", units, RunMonitor(chatter=1, jsonl_path=tmp_path / "m.jsonl", run_id="r4"))
    worker = units["analyst_worker_0"]

    class Granted:  # declares nothing beyond the grant: the turn would go on to the model
        def tool_definitions(self):
            return []

    task = TurnTask(action="a", messages=[], base=None, source=Granted(), checks=None)
    worker.seat.path.write_text(worker.seat.path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(SeatError, match="changed outside the runtime"):
        asyncio.run(worker.run_turn(task))


@pytest.mark.parametrize("edit, says", [
    ({"toolkits": []}, "seat analyst_worker_0: unit analyst runs its tools in its toolkits' processes; name at "
                       "least one toolkit"),
    ({"reach": {"read": ["runs", "software", "toolkits"], "write": ["own"], "stores": {"db": "producer"},
                "network": True, "environments": "all"}},
     "seats: an executing unit's reach would include a toolkit it does not name"),
])
def test_a_seat_edit_is_checked_as_its_template_is(tmp_path, two_toolkits, edit, says):
    """Review P3, P4: an executing seat naming no toolkit, or reading another toolkit's checkout, is
    refused before any file is written."""
    with pytest.raises(SeatError) as refused:
        _wire("r13", _units(1), RunMonitor(chatter=1, jsonl_path=None, run_id="r13"),
              edits={"analyst_worker_0": edit})
    assert says in str(refused.value)
    assert not list(seats_dir("r13").glob("*.yaml"))


def test_a_seat_whose_model_role_runs_on_an_sdk_is_refused_the_pipeline(tmp_path, monkeypatch):
    """Review: a ``model`` edit onto a role whose member names an SDK runtime is checked as the
    templates are (``check_unit_runtimes``): a seat holding the coding pipeline runs on our loop."""
    from auto_research.units import runtime as units_runtime
    from tests.seats import seat, seated

    monkeypatch.setitem(units_runtime.RUNTIMES, "claude-agent-sdk", "tests.runtimes:ScriptedRuntime")
    with seated(new_roles=("sdk_analyst",), sdk_analyst=seat("anthropic", "claude-sonnet-5", harness="claude-agent-sdk")):
        with pytest.raises(SeatError, match="a unit holding the coding pipeline"):
            _wire("r14", _units(1), RunMonitor(chatter=1, jsonl_path=None, run_id="r14"),
                  edits={"analyst_lead": {"model": "sdk_analyst"}})


def test_two_runs_of_the_process_hold_their_own_pipeline_targets(tmp_path):
    """Row K1: a pipeline's target travels with its sessions, never through a process-wide binding,
    so a second run of the process holding the contract may grant another target (here: none)."""
    from auto_research.graph import runtime

    runtime._CONTRACT_RUNS.update({"r15a", "r15b"})
    try:
        first = _wire("r15a", _units(1), RunMonitor(chatter=1, jsonl_path=None, run_id="r15a"))
        second = _wire("r15b", _units(1), RunMonitor(chatter=1, jsonl_path=None, run_id="r15b"),
                       edits={"analyst_lead": _authors()})
        assert first["analyst_lead"].definition.author_toolkit == "research_toolkit"
        assert second["analyst_lead"].definition.author_toolkit is None
    finally:
        runtime._CONTRACT_RUNS.difference_update({"r15a", "r15b"})


def test_a_resume_reads_every_seats_grant_and_refuses_a_changed_file(tmp_path):
    """Row K8 (main's ruling): the toolkits a resumed run's pipelines author into are every seat's grant,
    a spawned child's included, each file read against the run's record; the starting templates' when
    the launch wrote no seat files; a file changed outside the runtime is refused."""
    from auto_research.graph.runtime import _resumed_pipelines
    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import add_seat

    assert _resumed_pipelines("never-seeded") == ["research_toolkit"]  # the lead's template
    _wire("r16", _units(1), RunMonitor(chatter=1, jsonl_path=None, run_id="r16"),
          edits={"analyst_lead": _authors()})
    assert _resumed_pipelines("r16") == []
    child = definition_of("analyst")
    add_seat("r16", "reviewer/c1_0", child.model_copy(update={"grant": child.grant.model_copy(
        update={"author_tools": ("research_toolkit",)})}))
    assert _resumed_pipelines("r16") == ["research_toolkit"]  # the child's grant
    path = seats_dir("r16") / "analyst_lead.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("author_tools: []",
                                                             "author_tools: [research_toolkit]"), encoding="utf-8")
    with pytest.raises(SeatError, match="changed outside the runtime"):
        _resumed_pipelines("r16")


def test_a_resume_is_refused_for_a_dirty_checkout_a_seat_authors_into_and_for_a_seat_file_from_before_k6(
        two_toolkits):
    """Row K8 (main's ruling Q2): a resume never resets a toolkit checkout. A checkout a seat of the run
    authors into that holds an edit nobody committed is a person's work: the resume is refused, the
    files named; a checkout no seat authors into is left to the preflight. A seat file written before
    row K6 (``grant.children``) is refused too, before anything is written."""
    import subprocess

    from auto_research.graph.runtime import _pipeline_refusal

    a, b = two_toolkits
    _wire("r17", _units(1), RunMonitor(chatter=1, jsonl_path=None, run_id="r17"),
          edits={"analyst_worker_0": _authors("research_toolkit")})
    assert _pipeline_refusal("r17") is None
    (b / "notes.txt").write_text("a person's edit\n", encoding="utf-8")
    assert _pipeline_refusal("r17") is None  # no seat authors into beta_toolkit
    (a / "notes.txt").write_text("a person's edit\n", encoding="utf-8")
    refusal = _pipeline_refusal("r17")
    assert refusal is not None and "toolkit research_toolkit" in refusal and "notes.txt" in refusal
    assert (a / "notes.txt").read_text(encoding="utf-8") == "a person's edit\n"  # never reset
    (a / "notes.txt").unlink()
    assert not subprocess.run(["git", "status", "--porcelain"], cwd=a, capture_output=True, text=True).stdout
    # A seat file of the shape written before row K6, recorded under its own hash (so only its shape fails).
    from auto_research.units.seats import record_path

    path = seats_dir("r17") / "analyst_lead.yaml"
    old = yaml.safe_load(path.read_text(encoding="utf-8"))
    old["grant"] = {"children": old["grant"]["spawn"]}
    old["coding_pipeline"] = "research_toolkit"
    path.write_text(yaml.safe_dump(old), encoding="utf-8")
    record = json.loads(record_path("r17").read_text(encoding="utf-8"))
    record["analyst_lead"] = hashlib.sha256(path.read_bytes()).hexdigest()
    record_path("r17").write_text(json.dumps(record), encoding="utf-8")
    refusal = _pipeline_refusal("r17")
    assert refusal is not None and "before a unit's grant became its allow-list" in refusal



def test_a_resume_names_the_git_lock_a_landing_cut_mid_fast_forward_left(two_toolkits):
    """Main's K8 ruling 12: a kill inside the queue's ``merge --ff-only`` can leave git's lock; the resume
    is refused naming the lock file, so a person can remove it."""
    from auto_research.graph.runtime import _pipeline_refusal

    a, _b = two_toolkits
    _wire("r18", _units(1), RunMonitor(chatter=1, jsonl_path=None, run_id="r18"))
    assert _pipeline_refusal("r18") is None  # the lead's template authors into research_toolkit
    lock = a / ".git" / "index.lock"
    lock.write_text("")
    refusal = _pipeline_refusal("r18")
    assert refusal is not None and str(lock) in refusal and "remove the lock" in refusal


def test_the_store_cli_names_the_toolkits_when_several_are_declared(two_toolkits):
    """Review item 9: ``produce`` outside a run takes ``--toolkit`` when several are declared."""
    from auto_research.store.__main__ import _toolkit

    with pytest.raises(SystemExit, match="name one with --toolkit .*research_toolkit, beta_toolkit"):
        _toolkit(None)
    assert _toolkit("beta_toolkit").name == "beta_toolkit"
    with pytest.raises(SystemExit, match="'nowhere' is not declared"):
        _toolkit("nowhere")


def _topology(run_id, edits, units):
    from auto_research.graph.runtime import check_seat_topology

    asyncio.run(check_seat_topology(run_id, _seat_topology(units, edits), resume=False, monitor=None))


def test_the_topology_check_refuses_a_report_the_seats_role_cannot_file(tmp_path):
    """Re-review Q1: refused before the preflight (and before any file), not only after seeding."""
    with pytest.raises(SeatError, match="seat analyst_worker_0: report: .*'reviewer_report' is not one"):
        _topology("q1", {"analyst_worker_0": {"report": "reviewer_report"}}, _units(1))
    with pytest.raises(SeatError, match="seat analyst_worker_0: report:"):
        _wire("q1", _units(1), RunMonitor(chatter=1, jsonl_path=None, run_id="q1"),
              edits={"analyst_worker_0": {"report": "reviewer_report"}})
    assert not list(seats_dir("q1").glob("*.yaml"))


def test_a_pipeline_target_no_unit_the_holder_reaches_runs_is_refused(tmp_path, two_toolkits):
    """Re-review Q2, restored at step 6a row D2: the coordinator authoring into a toolkit that neither it,
    the analyst template it spawns nor its starting children run would commit tools no unit calls."""
    from tests.test_toolkits_per_unit import BETA

    refused = f"seat analyst_lead: grant.author_tools: no unit could call a tool committed to {BETA}"
    with pytest.raises(SeatError, match=refused):
        _topology("q2", {"analyst_lead": _authors(BETA)}, _units(2))
    _topology("q2", {"analyst_lead": _authors(BETA), "analyst_worker_1": {"toolkits": [BETA]}},
              _units(2))  # a starting child of the coordinator on it: accepted
    no_workers = {n: u for n, u in _units(1).items() if not n.startswith("analyst_worker")}
    with pytest.raises(SeatError, match=refused):  # no starting child, and the analyst template runs another
        _topology("q2", {"analyst_lead": _authors(BETA)}, no_workers)


class _OnToolkit:
    """A worker on one toolkit (its registry's contracts), filing ``report`` (with a ``tool_request``
    brief beside it when ``asks``) and keeping its task."""

    def __init__(self, contract, report, asks=False):
        from types import SimpleNamespace

        self.registry = SimpleNamespace(contracts=lambda: [contract])
        self.report, self.tasks, self.asks = report, [], asks

    @property
    def filed_briefs(self):
        from auto_research.schemas import AnalystToolRequest
        from tests.briefs import filed

        return filed("tool_request", AnalystToolRequest(
            arguments=[{"name": "x", "kind": "parameter"}], returns=[{"key": "y"}],
            science_context="c", expected_behavior="b", proposed_tool_name="t",
            validation_data=[{"store": "db", "bucket": "data", "key": "k/s/a.dat", "version_id": "v1"}],
        )) if self.asks else {}

    async def analyze(self, task, *, peer_reports=(), key=None):
        self.tasks.append(task)
        return self.report


# ── through the launch: run_research(seats=...) ───────────────────────────────────────────


class _Never:
    """A seat that is no unit (a duck-typed fake): it has no seat file and is never reached."""

    last_receipts: dict = {}


class _Seated(Exception):
    """Raised by the spy once `wire_seats` returned: the run's setup stops there (and closes)."""


def _launch(tmp_path, monkeypatch, *, run_id: str, workers: int = 1, edits=None, **options) -> object:
    """`run_research` on this process's configuration up to its wired seats (`wire_seats`, spied and
    delegated: what each worker holds is read before the setup closes), its seats real units on a
    model that is never called. Returns what the spy read."""
    from auto_research import run_research
    from auto_research.graph import runtime

    seen: dict = {}
    real = runtime.wire_seats

    async def spy(seats, **kwargs):
        wired = await real(seats, **kwargs)
        workers = [u for n, u in wired.units.items() if n.startswith("analyst_worker")]
        seen["definitions"] = {w.seat.instance: w.definition for w in workers}
        seen["tools"] = [sorted(t for t in w.registry.list_tools() if not t.startswith("mcp."))
                         for w in workers]
        seen["pipeline"] = wired.units["analyst_lead"].definition.author_toolkit
        raise _Seated

    monkeypatch.setattr(runtime, "wire_seats", spy)
    with pytest.raises(_Seated):
        asyncio.run(asyncio.wait_for(run_research(
            "q", run_id=run_id, human_channel="none", monitor_jsonl=tmp_path / "monitor.jsonl",
            report_formats=[], topology=_seat_topology(_units(workers), edits),
            **options), timeout=120))
    monkeypatch.setattr(runtime, "wire_seats", real)
    return seen


@pytest.mark.parametrize("seats, says", [
    ({"analyst_worker_0": {"toolkit": []}}, "seat analyst_worker_0: toolkit: unknown field"),
    ({"analyst_lead": _authors("nowhere")}, "seat analyst_lead: grant.author_tools: unknown name 'nowhere'"),
])
def test_the_launch_refuses_an_unknown_seat_field_or_pipeline_target_before_its_preflight(
        tmp_path, monkeypatch, seats, says):
    """Review ruling 0: the topology is checked before the preflight's paid checks run, recorded on the
    ledger, and nothing is written."""
    from auto_research import run_research
    from auto_research.agents.roles import AnalystAgent
    from auto_research.graph import runtime
    from tests.test_react_ceiling import _hermetic_run

    _hermetic_run(tmp_path, monkeypatch)
    ran: list[str] = []

    async def preflight(**_):
        ran.append("preflight")

    monkeypatch.setattr(runtime, "run_preflight", preflight)
    with pytest.raises(SeatError) as refused:
        asyncio.run(asyncio.wait_for(run_research(
            "q", run_id="refused", human_channel="none", monitor_jsonl=tmp_path / "monitor.jsonl",
            report_formats=[], topology=_seat_topology(_units(1), seats)), timeout=60))
    assert says in str(refused.value)
    assert not ran
    assert not list(seats_dir("refused").glob("*.yaml"))  # refused before any file is written
    lines = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text(encoding="utf-8").splitlines()]
    (recorded,) = [line for line in lines if line["event"] == "unit.seat.refused"]
    assert recorded["level"] == 1 and says in recorded["data"]["error"]


@pytest.mark.slow
def test_a_launch_runs_two_workers_on_two_toolkits_from_their_seat_files_and_a_resume_reads_them(
        two_toolkits, tmp_path, monkeypatch):
    """The exit of row L1g-b: one edit at the launch puts the second worker on the second toolkit;
    each worker's registry is its seat's toolkit; every seat file's hash is on the ledger; a resume
    reads the files (the edit holds). A resume of a run whose launch recorded its topology refuses a
    topology given again (``graph.router.launch_mismatch``, ``tests/test_router.py``)."""
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph import runtime
    from tests.test_toolkits_per_unit import BETA, BETA_PKG, _need_jail

    _need_jail()
    a, b = two_toolkits
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))

    async def preflight(**_):
        return None

    monkeypatch.setattr(runtime, "run_preflight", preflight)
    monkeypatch.setattr(runtime, "start_run_stores", lambda *a, **k: asyncio.sleep(0))
    run_id = "seats-two-toolkits"
    edit = {"analyst_worker_1": {"toolkits": [BETA]}}

    first = _launch(tmp_path, monkeypatch, run_id=run_id, workers=2, edits=edit)
    assert first["definitions"]["analyst_worker_0"].toolkits == ("research_toolkit",)
    assert first["definitions"]["analyst_worker_1"].toolkits == (BETA,)
    assert {t.split(".")[0] for t in first["tools"][0]} == {"research_toolkit"}
    assert first["tools"][1] == [f"{BETA}.{BETA_PKG}.count_words"]
    assert first["pipeline"] == "research_toolkit"  # the lead's grant
    written = yaml.safe_load((seats_dir(run_id) / "analyst_worker_1.yaml").read_text(encoding="utf-8"))
    assert written["toolkits"] == [BETA] and written["name"] == "analyst"
    seeded = {line["data"]["instance"]: line["data"] for line in _seat_lines(tmp_path / "monitor.jsonl")}
    assert set(seeded) == {"reviewer", "librarian_io", "analyst_lead", "analyst_worker_0", "analyst_worker_1"}
    for name, data in seeded.items():
        assert data["how"] == "seeded"
        assert data["sha256"] == hashlib.sha256((seats_dir(run_id) / f"{name}.yaml").read_bytes()).hexdigest()

    again = _launch(tmp_path, monkeypatch, run_id=run_id, workers=2, resume=True)
    assert again["definitions"]["analyst_worker_1"].toolkits == (BETA,)
    assert again["tools"] == first["tools"]
    assert [line["data"]["how"] for line in _seat_lines(tmp_path / "monitor.jsonl")].count("read") == 5


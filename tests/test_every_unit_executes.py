"""Row E1 (module unit_repl, user rulings 2026-12-04 1, 4, Q5, Q6, Q15; main's rulings on findings 3 and
D1's R1, R3): every team unit executes. The three templates (reviewer, librarian_io, analyst) each get a
REPL and shell on ``research_toolkit``; the overseer alone keeps ``execution: false``. Store keys: reviewer
and librarian ``reader``, every analyst ``producer`` (a coordinating analyst is a plain analyst; the
analyst template reads papers and every toolkit's source); ``reach.stores`` needs ``execution``. One
provider per team unit; a reader's call of a tool that writes a store is refused before it runs (the tool
stays declared). Model-read texts name the toolkit's catalog tool, never the removed catalog query."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
import yaml

from auto_research.units import DefinitionError, load_definitions
from tests.test_unit_definitions import _copy_units

TEAM = ("reviewer", "librarian_io", "analyst")
FIXTURE = Path(__file__).parent / "fixtures" / "report_tool_definitions.json"
SRC = Path(__file__).resolve().parents[1] / "src" / "auto_research"


def _edited(tmp_path, name: str, **fields):
    folder = _copy_units(tmp_path)
    path = folder / f"{name}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    for dotted, value in fields.items():
        *keys, last = dotted.split("__")
        target = data
        for key in keys:
            target = target[key]
        target[last] = value
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return folder, path


# ── the definitions ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ("reviewer", "librarian_io"))
def test_a_team_definition_without_execution_is_refused_at_load(tmp_path, name):
    folder, path = _edited(tmp_path, name, execution=False, toolkits=[], tool_sets=["read_file"] if name == "reviewer" else ["literature"])
    with pytest.raises(DefinitionError) as refused:
        load_definitions(folder)
    assert str(refused.value).startswith(f"{path}: ") and "execution" in str(refused.value), refused.value


def test_an_executing_definition_naming_no_toolkit_is_refused_at_load(tmp_path):
    folder, path = _edited(tmp_path, "analyst", toolkits=[])
    with pytest.raises(DefinitionError) as refused:
        load_definitions(folder)
    assert "toolkits" in str(refused.value), refused.value


def test_store_keys_need_execution(tmp_path):
    folder, path = _edited(tmp_path, "overseer", reach__stores={"db": "reader"})
    with pytest.raises(DefinitionError) as refused:
        load_definitions(folder)
    assert "reach.stores" in str(refused.value) and "execution" in str(refused.value), refused.value


def test_the_overseer_alone_keeps_no_execution():
    """Guard: the run-only overseer runs no process (D1 of the plan)."""
    from auto_research.units.definitions import RUN_ONLY_DEFINITIONS

    definitions = load_definitions()
    assert RUN_ONLY_DEFINITIONS == {"overseer", "colead"}
    assert definitions["overseer"].execution is False and definitions["overseer"].toolkits == ()
    # Row C1: the co-lead executes over the submitted tree and names no toolkit (its code is navigation).
    assert definitions["colead"].execution is True and definitions["colead"].toolkits == ()


def test_every_team_template_executes_on_the_toolkit_with_its_store_role():
    definitions = load_definitions()
    roles = {"reviewer": "reader", "librarian_io": "reader", "analyst": "producer"}
    for name in TEAM:
        d = definitions[name]
        assert d.execution and list(d.toolkits) == ["research_toolkit"], name
        assert list(d.reach.write) == ["own"] and d.reach.environments == "all", (name, d.reach)
        assert dict(d.reach.stores) == {"db": roles[name]}, (name, d.reach.stores)
    assert {"runs", "software", "papers", "toolkits"} <= set(definitions["analyst"].reach.read)


def test_the_coordinator_is_a_plain_analyst_with_its_summary_model_and_grant():
    from auto_research.graph.runtime import configured_topology
    from auto_research.schemas.topology import COORDINATOR_EDITS

    assert set(COORDINATOR_EDITS) <= {"summary", "grant"}
    (lead,) = [s for s in configured_topology().seats if s.name == "analyst_lead"]
    assert set(lead.edits) <= {"summary", "model", "grant"}, sorted(lead.edits)


# ── the wiring: one provider per team unit ───────────────────────────────────


def test_the_read_only_wiring_of_team_units_is_gone():
    from auto_research.units import unit, wiring

    assert not hasattr(wiring, "readonly_tools_for") and not hasattr(wiring, "READ_ONLY_SETS")
    assert not hasattr(unit.Unit, "read_only_source")


def test_each_seat_is_offered_the_shell_its_toolkits_tools_and_its_role_tools():
    """What production offers each seat (the fixture the drivers record, re-recorded by its own test)."""
    from auto_research.units.definitions import EXECUTION_TOOLS

    offered = json.loads(FIXTURE.read_text(encoding="utf-8"))
    role_tools = {"reviewer": {"read_paper", "text_search"}, "librarian": {"search_literature", "read_paper"},
                  "lead": set(), "worker": set()}
    for seat, own in role_tools.items():
        names = set(offered[seat]["names"])
        assert set(EXECUTION_TOOLS) <= names, (seat, sorted(names))
        assert any(n.startswith("research_toolkit_") for n in names), (seat, sorted(names))
        assert own <= names, (seat, sorted(own - names))


@pytest.mark.parametrize("role, runs", [("reader", False), ("producer", True)])
def test_a_readers_call_of_a_store_writing_tool_is_refused_before_it_runs(tmp_path, monkeypatch, role, runs):
    """A unit holding ``reader`` keys calls a tool whose manifest ``writes`` the store: answered with the
    refusal before the call reaches its REPL; a producer's call reaches it."""
    from auto_research import toolkit_contract
    from auto_research.agents.react import SandboxToolProvider
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.registry import ToolkitRegistry
    from tests.doubles import FakeSandbox
    from tests.fixtures import toolkit as fixture
    from tests.fixtures.reach import close_openers, opener_for
    from tests.test_toolkits_per_unit import A_CONTRACT, ANALYSIS_PREFIX

    root = fixture.build_toolkit(tmp_path / "toolkit", env_base=ANALYSIS_PREFIX.name)
    config = fixture.write_config(tmp_path / "config", root, analysis_prefix=ANALYSIS_PREFIX, toolkits=[A_CONTRACT(root)])
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    toolkit_contract.reset()
    ran: list[str] = []
    sandbox = FakeSandbox(tool_fn=lambda module, fn, args: ran.append(fn) or {"exit_code": 0, "stdout": "{}"})
    try:
        provider = SandboxToolProvider(
            ToolkitRegistry(toolkit_contract.toolkit_named(fixture.TOOLKIT_NAME)), sandbox, cwd=tmp_path / "w",
            receipts=ReceiptStore(tmp_path / "receipts"), receipt_source="unit_a", opener=opener_for(tmp_path),
            store_roles={"db": role})
        out = asyncio.run(provider.execute(f"{fixture.TOOLKIT_NAME}.other_utils.copy_record", {
            "src": {"store": "db", "bucket": "ixpe", "key": "k/a.txt", "version_id": "v1"}, "subject": "s"}))
    finally:
        close_openers()
        toolkit_contract.reset()
    if runs:
        assert "where you hold reader keys" not in out.text
    else:
        assert out.is_error and ran == [], (out.text, ran)
        assert "this tool writes store db, where you hold reader keys; brief or ask an analyst that produces it" \
            in out.text, out.text


# ── the texts a model reads ──────────────────────────────────────────────────


def test_no_prompt_span_turns_on_execution():
    from auto_research.agents.prompts import SPAN_TERMS

    assert "execution" not in SPAN_TERMS
    prompts = Path(__file__).resolve().parents[1] / "prompts"
    assert [p.name for p in prompts.glob("*.md") if re.search(r"<\?[a-z_!&|]*execution", p.read_text(encoding="utf-8"))] == []


def test_no_model_read_text_names_the_removed_catalog_query():
    files = ("schemas/toolspec.py", "schemas/analysis.py", "agents/report_edit.py", "sandbox/gate.py", "store/health.py")
    named = [f for f in files if re.search(r"catalog query", (SRC / f).read_text(encoding="utf-8"), re.IGNORECASE)]
    assert named == []


# ── the reviewer and the librarian file evidence they produced (main's ruling on E1's F6; Q5, Q15) ──


def _store_view(run, role: str) -> None:
    """The store's records lie outside the code under test: ``role``'s view of them is the stand-in the
    drivers give each working analyst (``tests.fixtures.store_records``), which records a call on the
    pinned record as that call's read, as production does for a store with no read records."""
    from tests.doubles import StoreRecordsStandIn
    from tests.invariants.drivers import SEAT_NAMES, STORE_RECORD, VALIDATION_RECORD

    run.units[SEAT_NAMES[role]].store_records = StoreRecordsStandIn(held=(STORE_RECORD, VALIDATION_RECORD))


def _rerun(run, role: str, product=None) -> list:
    """``role`` runs the fixture toolkit's band summary on ``product`` (default the run's product), reduced
    from the stored object it names (the pinned record), and files a report citing the ratio it returned."""
    from tests.invariants.drivers import STORE_RECORD, handles_shown, tool_named

    source, product = run.source(role), str(product or run.product)
    claim = lambda sent: f"The band ratio is {{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}."  # noqa: E731
    return [lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": product, "src": dict(STORE_RECORD)}),
            *run.file_script(role, claim=claim)]


def _boxes(run, turn) -> set[str]:
    """The boxes the runtime draws, for a reader, around the values the turn's filed report cites."""
    from auto_research.provenance.bindings import render_values

    return set(re.findall(r"⟦(\w+) ", render_values(turn.report.model_dump_json(), run.receipts)))


@pytest.mark.slow
def test_the_reviewer_reproduces_a_value_from_a_stored_record_and_files_it_in_the_evidence_box(tmp_path):
    """The reviewer re-runs a toolkit tool on a stored record (user ruling Q15: checking is reproducing)
    and files its report to the human citing the value: production's report jobs accept it, lineage
    included (its chain reaches the store), and the value is drawn in the evidence box."""
    from tests.invariants.drivers import open_run

    async def go():
        async with open_run(tmp_path) as run:
            _store_view(run, "reviewer")
            return run, await run.turn("reviewer", _rerun(run, "reviewer"))

    run, turn = asyncio.run(go())
    assert turn.error is None and turn.report is not None, turn.error
    results = [run.receipts.get(h) for h in turn.handles("r")]
    assert [(r.handle.split(":")[0], r.toolkit) for r in results if r.toolkit] == [("rev", "research_toolkit")]
    assert _boxes(run, turn) == {"evidence"}


@pytest.mark.slow
def test_the_librarian_checks_a_stored_record_files_the_value_and_its_parent_cites_it(tmp_path):
    """The librarian (user ruling Q5: it checks real data against the literature) opens a paper, re-runs a
    toolkit tool on a stored record, and files its literature report citing the value beside the paper
    its finding rests on: production's report jobs accept it (lineage included), the value is in the
    evidence box, and its parent, the reviewer, is handed the report and cites the value in turn."""
    from tests.invariants.drivers import handles_in, open_run

    async def go():
        async with open_run(tmp_path) as run:
            _store_view(run, "librarian")
            # The product, in the one folder of the run the librarian's reach reads (its own).
            mine = run.workdir("librarian") / "product.csv"
            mine.write_bytes(run.product.read_bytes())
            turn = await run.turn("librarian", _rerun(run, "librarian", mine))  # its filing opens the paper first
            value = handles_in(turn.report.model_dump_json(), run.source("librarian"), "r") if turn.report else []
            claim = f"The librarian's band ratio is {{{{{value[0]}#/ratio}}}}." if value else "none"
            return run, turn, await run.consume(turn, run.file_script("reviewer", claim=claim))

    run, turn, handoff = asyncio.run(go())
    assert turn.error is None and turn.report is not None, turn.error
    assert _boxes(run, turn) == {"evidence"}
    assert handoff.consumer == "reviewer" and handoff.turn.error is None, handoff.turn.error
    assert _boxes(run, handoff.turn) == {"evidence"}

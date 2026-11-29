"""The exit guard and the report tool set (Phase 3 step 1, B1): ``guard/exit.py``, ``guard/report.py``.

No provider declares a report tool any more: ``write_report``, ``edit_report`` and ``turn_end`` are
composed beside the provider's tools (``guard.report.compose``, called by ``loop_hooks.tool_set``).
These tests drive that composition through the roles' own turns (the freeze suite's drivers, which
build the four seats as ``run_research`` does) and through the production providers:

- every role is offered exactly the definitions it was offered before B1, in the same order:
  ``tests/fixtures/report_tool_definitions.json`` holds each role's tool names and its three report
  definitions as the pre-B1 tree declared them (captured 2026-11-18 through the same drivers);
  regenerate it only for a change of a definition that is meant;
- the parity pin of Phase 3 step 1 C2 (captured 2026-11-21 from the tree before C2 moved anything):
  the sha256 of each seat's whole declared set as the ledger hashes it (``tools_json``), with the
  run's own paths and id written as placeholders, for every seat and for a worker whose sandbox has
  no environment and a lead that reads a store catalog;
- a call after an accepted ``turn_end`` in its batch is answered and never run;
- an accepted ``turn_end`` locks every report of the turn, a brief included (minted once);
- the librarian keeps its own editor, validator and lock behind the shared tools.

Regenerate the fixture (only for a definition change that is meant) from the repository root with
``REGEN_REPORT_TOOL_DEFINITIONS=1 pytest tests/test_guard_exit.py -k regenerate``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from auto_research.agents import loop_hooks, react
from auto_research.agents.react import (
    EDIT_REPORT_TOOL,
    TURN_END_TOOL,
    WRITE_REPORT_TOOL,
    LeadCycle,
    ReadOnlyToolProvider,
    ReportWorkspace,
    SandboxToolProvider,
)
from auto_research.guard import exit as guard_exit
from auto_research.guard import report as guard_report
from auto_research.guard.report import REPORT_TOOLS, TURN_END_UNAVAILABLE, compose, surface_of
from auto_research.schemas import AnalystReport
from tests.invariants.drivers import CLAIM, NEW_TOOL, NOT_RUN, open_run, report_content, report_tools
from tests.report_composition import with_report_tools

FIXTURE = Path(__file__).parent / "fixtures" / "report_tool_definitions.json"
GOLDEN = json.loads(FIXTURE.read_text())
REGENERATE = "REGEN_REPORT_TOOL_DEFINITIONS=1 pytest tests/test_guard_exit.py -k regenerate"


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Model calls are traced to no service: the drivers' scripted provider is the only network."""
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


def _offered_json(result) -> list[str]:
    """Every distinct tool set the turn's model calls were offered, as the ledger records it (the
    ``tools_json`` text ``tools_sha256`` hashes)."""
    seen: list[str] = []
    for event in result.events:
        for part in (event.get("data") or {}).values():
            if isinstance(part, dict) and part.get("tools_json") and part["tools_json"] not in seen:
                seen.append(part["tools_json"])
    return seen


def _offered(result) -> list[list[dict]]:
    """Every distinct tool set the turn's model calls were offered, as the ledger records it."""
    return [json.loads(t) for t in _offered_json(result)]


def _pinned_sha(run, tools_json: str) -> str:
    """The sha256 of a declared set as the ledger hashes it, with what differs between runs and
    machines written as placeholders: the run's folder (its toolkit, runtime and configuration),
    its id, and the analysis environment's prefix."""
    text = (tools_json.replace(str(run.tmp_path), "<run_folder>").replace(run.run_id, "<run_id>")
            .replace(sys.prefix, "<prefix>"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _assert_as_before(role: str, offered: list[dict], sha: str | None = None) -> None:
    golden = GOLDEN[role]
    assert [d["name"] for d in offered] == golden["names"], role
    report = [d for d in offered if d["name"] in REPORT_TOOLS]
    # Whole definitions, key order included: `tools_sha256` hashes them in insertion order.
    assert [json.dumps(d) for d in report] == [json.dumps(d) for d in golden["report_tools"]], role
    if sha is not None:
        # The whole declared set, every definition and key (the C2 parity pin).
        assert sha == golden["tools_sha256"], role


def _run(coro):
    return asyncio.run(coro)


# ── through each role's own turn ───────────────────────────────────────────────────────────


def test_each_role_is_offered_its_report_tools_exactly_as_before(tmp_path):
    """Each role files through the composed report tools, and is offered the definitions and the
    order it was offered before B1; a resumed turn declares the set its turn ended with."""
    _, _, end = report_tools("worker")

    async def go():
        async with open_run(tmp_path) as run:
            turns = {role: await run.turn(role, run.file_script(role))
                     for role in ("reviewer", "librarian", "worker")}
            turns["lead"] = await run.turn("lead", run.file_script("lead"), handed=[turns["worker"]])
            resumed = await run.resume("worker", [(end, {"summary": "read"})])
            return turns, resumed, run

    turns, resumed, run = _run(go())

    for role, result in turns.items():
        assert result.filed, (role, result.error)
        offered = _offered(result)
        assert len(offered) == 1, role  # one declared set for the whole turn
        _assert_as_before(role, offered[0], _pinned_sha(run, _offered_json(result)[0]))
        assert [r.name for r in result.tool_results][-1] == TURN_END_TOOL
    assert resumed.error is None
    assert _offered(resumed) in ([], _offered(turns["worker"]))  # the same set: no new tools_json
    assert resumed.results_named(TURN_END_TOOL) and not resumed.results_named(TURN_END_TOOL)[0].is_error


def test_the_lead_whose_cycle_authors_is_offered_the_brief_target_as_before(tmp_path):
    async def go():
        async with open_run(tmp_path, pipeline=True) as run:
            worker = await run.turn("worker", run.file_script("worker", tool_request=NEW_TOOL))
            return await run.turn("lead", run.file_script("lead"), handed=[worker]), run

    lead, run = _run(go())

    assert lead.filed, lead.error
    offered = _offered(lead)
    _assert_as_before("lead_pipeline", offered[0], _pinned_sha(run, _offered_json(lead)[0]))
    edit = next(d for d in offered[0] if d["name"] == EDIT_REPORT_TOOL)
    assert "report" in edit["input_schema"]["properties"]


async def _variant_turns(run) -> dict[str, object]:
    """The two seats the plain run does not show: a worker whose sandbox has no environment (no
    ``list_env``/``use_env``) and a lead that reads a store catalog (``catalog_query``; the drivers
    wire no store, so a stand-in login sits in the configured provider's catalog, never called)."""
    worker = await run.turn("worker", run.file_script("worker"))
    sandbox = run.seats["worker"].sandbox
    environment, sandbox.environment = sandbox.environment, None
    try:
        bare = await run.turn("worker", run.file_script("worker"))
    finally:
        sandbox.environment = environment
    lead = run.seats["lead"]
    configured, lead.tools.catalog = lead.tools.catalog, {"db": object()}
    try:
        catalog = await run.turn("lead", run.file_script("lead"), handed=[worker])
    finally:
        lead.tools.catalog = configured
    return {"worker_no_env": bare, "lead_catalog": catalog}


def test_a_worker_without_environment_and_a_lead_with_a_catalog_are_offered_their_sets_as_before(tmp_path):
    async def go():
        async with open_run(tmp_path) as run:
            return await _variant_turns(run), run

    turns, run = _run(go())

    for variant, result in turns.items():
        assert result.filed, (variant, result.error)
        _assert_as_before(variant, _offered(result)[0], _pinned_sha(run, _offered_json(result)[0]))


def test_a_call_after_an_accepted_turn_end_is_answered_never_run(tmp_path):
    write, edit, end = report_tools("reviewer")
    later = "A later account, written after the report was filed."

    async def go():
        async with open_run(tmp_path) as run:
            script = run.file_script("reviewer")
            script[-1] = [(end, {"summary": "filed"}),
                          (edit, {"old_string": CLAIM, "new_string": later})]
            return await run.turn("reviewer", script), run.report_file("reviewer")

    result, stored = _run(go())

    assert result.filed
    by_tool = {r.name: r for r in result.tool_results}
    assert not by_tool[end].is_error
    assert by_tool[edit].is_error and NOT_RUN in by_tool[edit].text
    assert CLAIM in result.report.model_dump_json() and later not in stored.read_text(encoding="utf-8")


# ── the composition over the production providers ──────────────────────────────────────────


class _NoTools:
    """A toolkit registry with no tools (the worker's own tools are not under test here)."""

    def tool_definitions(self) -> list[dict]:
        return []


def _worker(tmp_path: Path) -> tuple[SandboxToolProvider, ReportWorkspace]:
    workspace = ReportWorkspace(report_path=tmp_path / "w.jsonl", report_model=AnalystReport,
                                catalog={"self": []})
    return SandboxToolProvider(_NoTools(), object(), report_workspace=workspace), workspace


def test_no_provider_declares_a_report_tool(tmp_path):
    from tests.test_librarian import _provider

    worker, workspace = _worker(tmp_path / "w")
    lead = ReadOnlyToolProvider(roots=[tmp_path], cycle=LeadCycle(), report_workspace=workspace,
                                turn_end_validator=lambda: [])
    librarian = _provider(tmp_path / "lib")._provider  # the raw provider beneath the composition
    for provider in (worker, lead, librarian):
        assert not REPORT_TOOLS & {d["name"] for d in provider.tool_definitions()}
        assert REPORT_TOOLS <= set(compose(provider).names())


def test_a_unit_that_writes_no_report_is_offered_no_report_tool(tmp_path):
    """The co-lead's provider (no workspace, no validator) is its own tool set."""
    colead = ReadOnlyToolProvider(roots=[tmp_path], include_text_search=False)
    assert surface_of(colead) is None
    assert compose(colead).definitions() == colead.tool_definitions()


def test_the_edit_pair_and_turn_end_follow_what_the_provider_has_installed(tmp_path):
    """The reviewer and the lead: the edit pair with a workspace, turn_end with a validator, read
    live, so a role that installs either for one loop is offered it for that loop only."""
    provider = ReadOnlyToolProvider(roots=[tmp_path])
    tools = loop_hooks.tool_set(provider, free=frozenset(), terminal=frozenset())
    assert not REPORT_TOOLS & set(tools.names())
    provider.turn_end_validator = lambda: ["Write the report first."]
    assert REPORT_TOOLS & set(tools.names()) == {TURN_END_TOOL}
    refused = _run(tools.get(TURN_END_TOOL).execute({"summary": "s"}))
    assert refused.is_error and "Write the report first." in refused.text
    _, provider.report_workspace = _worker(tmp_path)
    assert REPORT_TOOLS <= set(tools.names())


def test_turn_end_without_a_validator_at_call_time_keeps_the_turn_open(tmp_path):
    """Fail closed: a turn_end whose unit holds no validator when the call runs (one model call's
    snapshot outliving the role's validator) is refused, and nothing is locked."""
    _, workspace = _worker(tmp_path)
    provider = ReadOnlyToolProvider(roots=[tmp_path], report_workspace=workspace,
                                    turn_end_validator=lambda: [])
    snapshot = loop_hooks.tool_set(provider, free=frozenset(), terminal=frozenset()).snapshot()
    provider.turn_end_validator = None
    refused = _run(snapshot.get(TURN_END_TOOL).execute({"summary": "s"}))
    assert refused.is_error and refused.text == TURN_END_UNAVAILABLE
    assert not workspace.locked


def test_a_report_tool_runs_only_through_the_report_surface(tmp_path):
    """Fail closed (§2b): a provider the guard holds no report surface for, which declares turn_end
    itself, cannot end its turn with it; nor can a stale snapshot whose surface is gone."""
    from auto_research.harness.tools import ToolOutcome

    class _Own:
        def tool_definitions(self) -> list[dict]:
            return [{"name": TURN_END_TOOL, "description": "", "input_schema": {"type": "object"}}]

        async def execute(self, name, arguments):
            return ToolOutcome(text="own turn_end")

    own = loop_hooks.tool_set(_Own(), free=frozenset(), terminal=frozenset({TURN_END_TOOL}))
    refused = _run(own.get(TURN_END_TOOL).execute({}))
    assert refused.is_error and refused.text == TURN_END_UNAVAILABLE

    provider = ReadOnlyToolProvider(roots=[tmp_path], turn_end_validator=lambda: [])
    snapshot = loop_hooks.tool_set(provider, free=frozenset(), terminal=frozenset()).snapshot()
    provider.turn_end_validator = None  # the surface is gone at call time
    refused = _run(snapshot.get(TURN_END_TOOL).execute({"summary": "s"}))
    assert refused.is_error and refused.text == TURN_END_UNAVAILABLE


def test_a_provider_tool_the_placement_does_not_name_is_a_wiring_fault(tmp_path):
    """A tool a provider gains in the report tools' neighbourhood is named by the report surface
    before it can move them: the loop's tool set refuses to build until then."""

    class _Grown(SandboxToolProvider):
        def tool_definitions(self) -> list[dict]:
            return [*super().tool_definitions(),
                    {"name": "new_tool", "description": "", "input_schema": {"type": "object"}}]

    _, workspace = _worker(tmp_path)
    provider = _Grown(_NoTools(), object(), report_workspace=workspace)
    with pytest.raises(RuntimeError, match="new_tool"):
        loop_hooks.tool_set(provider, free=frozenset(), terminal=frozenset())


def test_turn_end_sits_right_after_the_edit_pair_and_before_the_extra_tools(tmp_path):
    """The read-only roles' report tools: the edit pair, ``turn_end``, then the extra tools (the
    never-declared ``file_edit`` that once sat between them is gone, step 3)."""
    _, workspace = _worker(tmp_path)

    async def extra(arguments):
        return None

    provider = ReadOnlyToolProvider(
        roots=[tmp_path], include_text_search=False, report_workspace=workspace,
        turn_end_validator=lambda: [],
        extra_tools=[({"name": "extra", "description": "", "input_schema": {"type": "object"}}, extra)],
    )
    assert compose(provider).names()[-4:] == [EDIT_REPORT_TOOL, WRITE_REPORT_TOOL, TURN_END_TOOL, "extra"]


def test_turn_end_locks_the_report_and_a_locked_report_refuses_edits(tmp_path):
    worker, workspace = _worker(tmp_path)
    tools = with_report_tools(worker)
    draft = {"content": report_content("worker").replace(CLAIM, "Nothing ran.")}
    assert not _run(tools.execute(WRITE_REPORT_TOOL, draft)).is_error
    assert not workspace.locked
    assert not _run(tools.execute(TURN_END_TOOL, {"summary": "s"})).is_error
    assert workspace.locked
    late = _run(tools.execute(EDIT_REPORT_TOOL, {"old_string": "Nothing ran.", "new_string": "x"}))
    assert late.is_error and "locked by turn_end" in late.text
    assert "Nothing ran." in workspace.written_report.summary


def test_turn_end_locks_and_mints_every_brief_of_the_turn(tmp_path):
    """Ruling Q3 (C3): the lead's accepted turn_end locks its result report and each brief, and
    mints each brief once as a receipt."""
    from auto_research.agents.react import AUTHOR_CHAIN_TOOL, LEAD_REPORT_FIELDS, LEAD_STATUS_VALUES
    from auto_research.provenance.store import ReceiptStore
    from tests.test_chain_advance import _link

    from tests.chain_stub import holder_source

    store = ReceiptStore(tmp_path / "receipts")
    holder, cycle = holder_source()
    holder.receipts, holder.receipt_source, holder.turn_end_validator = store, "analyst_lead", lambda: []
    lead = with_report_tools(holder)
    lead.report_workspace = ReportWorkspace(
        report_path=tmp_path / "r.jsonl", report_model=AnalystReport, catalog={},
        prose_fields=LEAD_REPORT_FIELDS, status_values=LEAD_STATUS_VALUES, briefs=cycle.briefs,
    )
    filed = _run(lead.execute(AUTHOR_CHAIN_TOOL, {"first_link": _link(0), "additional_links": []}))
    assert not filed.is_error, filed.text
    brief = cycle.briefs["spec1"]
    assert brief.locked_by is None and brief.receipt is None
    ended = _run(lead.execute(TURN_END_TOOL, {"summary": "s"}))
    assert not ended.is_error, ended.text
    assert lead.report_workspace.locked and brief.locked_by == "turn_end"
    assert brief.receipt is not None and store.get(brief.receipt) is not None
    late = _run(lead.execute(EDIT_REPORT_TOOL, {"report": "spec1", "old_string": "a", "new_string": "b"}))
    assert late.is_error and "locked" in late.text


def test_turn_end_refuses_a_turn_whose_brief_is_invalid(tmp_path, monkeypatch):
    """Every report of the turn is validated (ruling Q3): an unlocked brief naming a handle that is
    no receipt of the run keeps the lead's turn open, named by its id. Without the briefs' check
    the same turn would be accepted."""
    from auto_research.agents.react import AUTHOR_CHAIN_TOOL, LEAD_REPORT_FIELDS, LEAD_STATUS_VALUES
    from tests.test_chain_advance import _link

    def lead_with_brief(root: Path):
        from tests.chain_stub import holder_source

        lead, cycle = holder_source()
        lead.turn_end_validator = lambda: []
        lead.report_workspace = ReportWorkspace(
            report_path=root / "r.jsonl", report_model=AnalystReport, catalog={},
            prose_fields=LEAD_REPORT_FIELDS, status_values=LEAD_STATUS_VALUES, briefs=cycle.briefs,
        )
        tools = loop_hooks.tool_set(lead, free=frozenset(), terminal=frozenset())
        link = {**_link(0), "science_context": "The band totals of {{analyst_worker_0:r99}} set the scale."}
        filed = _run(tools.get(AUTHOR_CHAIN_TOOL).execute({"first_link": link, "additional_links": []}))
        assert not filed.is_error, filed.text
        return tools, cycle

    tools, cycle = lead_with_brief(tmp_path / "a")
    refused = _run(tools.get(TURN_END_TOOL).execute({"summary": "s"}))
    assert refused.is_error and "brief spec1 · resolve:\n  - science_context, line 1:22: names analyst_worker_0:r99" in refused.text
    assert cycle.briefs["spec1"].locked_by is None

    async def no_brief_problems(workspace):
        return []

    monkeypatch.setattr(guard_report, "_open_brief_problems", no_brief_problems)
    tools, cycle = lead_with_brief(tmp_path / "b")
    assert not _run(tools.get(TURN_END_TOOL).execute({"summary": "s"})).is_error
    assert cycle.briefs["spec1"].locked_by == "turn_end"


def test_the_librarian_keeps_its_own_editor_validator_and_lock(tmp_path):
    """The librarian's report document, notes and refusals are its own (``LiteratureReport``): the
    shared tools run its editor and lock, and its turn_end runs its report class's jobs (row RC0)."""
    from tests.test_librarian import _read_one, _report

    librarian = _read_one(tmp_path)
    surface = surface_of(librarian._provider)
    assert surface.lock == librarian._lock
    assert [p.job for p in _run(surface.validator())] == ["parse"]  # nothing written yet
    refused = _run(librarian.execute(TURN_END_TOOL, {"summary": "s"}))
    assert refused.is_error and "No report has been written" in refused.text
    noted = _run(librarian.execute(WRITE_REPORT_TOOL, _report(support=("lib:p1", "lib:p7"))))
    assert ("turn_end will refuse until these are fixed:\nresult · resolve:\n  - Finding 1 cites 'lib:p7', "
            "which is not a document you opened in this pass.") in noted.text
    assert not _run(librarian.execute(WRITE_REPORT_TOOL, _report())).is_error
    assert not _run(librarian.execute(TURN_END_TOOL, {"summary": "s"})).is_error
    late = _run(librarian.execute(WRITE_REPORT_TOOL, _report(summary="Another summary.")))
    assert late.is_error and "locked by turn_end" in late.text


# ── where the moved pieces are read from ───────────────────────────────────────────────────


def test_the_moved_pieces_are_read_from_the_guard():
    for name in ("execute_turn_end", "execute_edit_report", "execute_write_report", "lock_turn_reports"):
        assert getattr(react, name) is getattr(guard_report, name)
    for name in ("SameBatchRefusal", "TerminalRequired", "TERMINAL_REQUIRED_NUDGE"):
        assert getattr(loop_hooks, name) is getattr(guard_exit, name)
    assert issubclass(loop_hooks.RoleEnd, guard_exit.Filing)


# ── the fixture's regeneration ─────────────────────────────────────────────────────────────


@pytest.mark.skipif(not os.environ.get("REGEN_REPORT_TOOL_DEFINITIONS"),
                    reason="writes the fixture; set REGEN_REPORT_TOOL_DEFINITIONS=1 to regenerate it")
def test_regenerate_the_report_tool_definitions_fixture(tmp_path):
    """Rewrites ``tests/fixtures/report_tool_definitions.json`` from what each role is offered now,
    through the same turns the parity tests drive."""
    (tmp_path / "plain").mkdir()
    (tmp_path / "pipe").mkdir()

    (tmp_path / "variants").mkdir()

    async def go():
        offered = {}

        def keep(run, turns):
            offered.update({role: (_offered(result)[0], _pinned_sha(run, _offered_json(result)[0]))
                            for role, result in turns.items()})

        async with open_run(tmp_path / "plain") as run:
            turns = {role: await run.turn(role, run.file_script(role))
                     for role in ("reviewer", "librarian", "worker")}
            turns["lead"] = await run.turn("lead", run.file_script("lead"), handed=[turns["worker"]])
            keep(run, turns)
        async with open_run(tmp_path / "pipe", pipeline=True) as run:
            worker = await run.turn("worker", run.file_script("worker", tool_request=NEW_TOOL))
            keep(run, {"lead_pipeline": await run.turn("lead", run.file_script("lead"), handed=[worker])})
        async with open_run(tmp_path / "variants") as run:
            keep(run, await _variant_turns(run))
        return offered

    offered = _run(go())
    fixture = {"_regenerate": REGENERATE, **{
        role: {"names": [d["name"] for d in defs],
               "report_tools": [d for d in defs if d["name"] in REPORT_TOOLS],
               "tools_sha256": sha}
        for role, (defs, sha) in offered.items()}}
    FIXTURE.write_text(json.dumps(fixture, indent=1, ensure_ascii=False) + "\n")

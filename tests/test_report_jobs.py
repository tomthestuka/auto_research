"""Report validation as a CI-style pipeline (row RC0, ``guard.jobs``, ``agents.report_jobs``): each
report class runs the jobs ``orchestration.yaml`` names, a refusal lists its problems under
``<report> · <job>:``, a parse problem stops that report's later jobs and the render waits for every
other job of the turn; the resolve job's additions (absent vs out-of-scope handles, a brief's store
records, a committed tool a link depends on); ``{{h#/$args/<name>}}`` as a value given to call h for
any argument kind (user ruling 4); the tool brief's signature and returns required (ruling 1); the
states of the links a link builds on shown to its coder and co-lead (ruling 6). Every check is driven
through production's entry points (the report tools, ``turn_problems``, ``check_bindings``)."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess

import pytest
from pydantic import ValidationError

from auto_research.agents.react import (
    ANALYST_REPORT_FIELDS, ANALYST_STATUS_VALUES, BriefReport, ReadOnlyToolProvider, ReportWorkspace,
    dependency_states,
)
from auto_research.store.records import StoreUnreachable
from auto_research.agents.report_edit import WRITE_REPORT_TOOL
from auto_research.agents.report_jobs import ReportJobsError, class_jobs, resolve_classes, turn_problems
from auto_research.guard.jobs import Job, Problem, UnitTurn, grouped, run
from auto_research.harness.loop import HarnessFault, RunIncident
from auto_research.provenance import ReceiptStore, ScopedLookup, check_bindings
from auto_research.schemas import AnalystReport, AnalystToolRequest, ToolSpec
from tests.fixtures.store_records import store_read
from tests.fixtures.toolkit import RECORDED_COMMIT, repo_report_jobs
from tests.report_composition import with_report_tools
from tests.test_chain_advance import _link

RECORD = {"store": "db", "bucket": "data", "key": "k/s/a.dat", "version_id": "v1"}


def _run(coro):
    return asyncio.run(coro)


# ── the pipeline's two rules and its refusal ───────────────────────────────────────────────────


def _job(name, stage, texts, seen):
    def check(turn, report):
        seen.append(name)
        return list(texts)
    return Job(name, stage, check)


def test_a_parse_problem_stops_its_reports_later_jobs_and_the_render_waits_for_every_report():
    seen: list[str] = []
    result = (_job("parse", "turn_end", ["no report"], seen), _job("resolve", "turn_end", ["x"], seen))
    brief = (_job("resolve", "turn_end", [], seen), _job("render", "turn_end", ["never"], seen))
    problems = run([("result", None, result), ("tool_request", None, brief)], "turn_end", UnitTurn(report=None))
    assert problems == [Problem("result", "parse", "no report")]
    assert seen == ["parse", "resolve"]  # the result's resolve skipped; the brief's resolve ran; no render
    seen.clear()
    clean = (_job("parse", "turn_end", [], seen), _job("render", "turn_end", ["compile failed"], seen))
    assert run([("result", None, clean)], "turn_end", UnitTurn(report=None)) == [
        Problem("result", "render", "compile failed")]
    assert grouped([Problem("result", "resolve", "a"), Problem("result", "resolve", "b"),
                    Problem("spec1", "resolve", "c")]) == [
        "result · resolve:", "  - a", "  - b", "brief spec1 · resolve:", "  - c"]


def _lead(tmp_path, store=None, source="analyst_lead"):
    from tests.seats import holder_source

    holder, chain = holder_source()
    cycle = None
    provider = with_report_tools(holder)
    workspace = ReportWorkspace(
        report_path=tmp_path / "r.jsonl", report_model=AnalystReport, catalog={},
        prose_fields=ANALYST_REPORT_FIELDS, status_values=ANALYST_STATUS_VALUES, briefs=chain.briefs,
        brief_ids=("tool_request",), report_class="analyst_report",
        receipts=ScopedLookup(store, own_source=source) if store is not None else None, receipt_source=source,
    )
    provider.report_workspace = workspace
    provider.turn_end_validator = lambda: turn_problems("analyst_report", UnitTurn(report=workspace))
    return provider, workspace, chain


def test_turn_end_lists_each_problem_under_its_report_and_job(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    provider, workspace, cycle = _lead(tmp_path, store)
    _run(provider.execute(WRITE_REPORT_TOOL, {"content": "# summary\nPD is {{analyst_worker_0:r98}}.\n# status\nsucceeded\n"}))
    _run(provider.execute(WRITE_REPORT_TOOL, {"report": "tool_request", "content": (
        "# proposed_tool_name\nfold\n# science_context\nRefit {{analyst_worker_0:r99}}.\n# expected_behavior\nb\n"
        '# arguments\n[]\n# returns\n{"key": "y"}\n')}))
    refused = _run(provider.execute("turn_end", {"summary": "s"}))
    assert refused.is_error
    text = refused.text
    assert text.startswith("Your turn cannot be ended yet:\nresult · resolve:\n  - summary, line 1:7: cites "
                           "analyst_worker_0:r98, which is not a receipt of this run.")
    assert "\nresult · route:\n  - The report declares status 'succeeded' and lists no findings." in text
    assert ("\nbrief tool_request · resolve:\n  - science_context, line 1:9: names analyst_worker_0:r99, which is not "
            "a receipt of this run.") in text
    assert text.index("result · resolve") < text.index("result · route") < text.index("brief tool_request")
    assert "\nFix these with your tools, then call turn_end again." in text


def test_a_failed_analyst_report_says_in_its_summary_what_was_attempted_and_what_blocked_it(tmp_path):
    """Main's ruling S2-11: an analyst report filed ``failed`` with an empty summary is refused, the
    refusal asking for what was attempted and what blocked it; written, it files."""
    from auto_research.agents.react import EMPTY_FAILED_SUMMARY, EMPTY_SUMMARY

    provider, workspace, cycle = _lead(tmp_path)
    _run(provider.execute(WRITE_REPORT_TOOL, {"content": "# status\nfailed\n"}))
    refused = _run(provider.execute("turn_end", {"summary": "s"}))
    assert refused.is_error and EMPTY_FAILED_SUMMARY in refused.text and EMPTY_SUMMARY not in refused.text
    _run(provider.execute(WRITE_REPORT_TOOL, {"content": (
        "# summary\nI ran the band summary; the product holds no rows above the cut, so nothing could "
        "be tabulated.\n# status\nfailed\n")}))
    assert not _run(provider.execute("turn_end", {"summary": "s"})).is_error


def test_a_write_names_what_turn_end_will_refuse_by_job(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    provider, _, _ = _lead(tmp_path, store)
    out = _run(provider.execute(WRITE_REPORT_TOOL, {"content": "# summary\nPD is 4.2 % {{analyst_worker_0:r98}}.\n"}))
    assert not out.is_error
    assert "turn_end will refuse until these are fixed:\nresult · resolve:\n  - summary, line 1:13: cites" in out.text
    bad = _run(provider.execute(WRITE_REPORT_TOOL, {"content": "# status\nsucceeded\n# status\nfailed\n"}))
    assert bad.is_error and bad.text.startswith("write_report: nothing changed.\nresult · parse:\n  - ")


# ── the classes are configuration ──────────────────────────────────────────────────────────────


def test_each_class_is_configured_once_in_pipeline_order_with_known_jobs():
    jobs = repo_report_jobs()
    assert set(resolve_classes({"report_jobs": jobs})) == set(jobs)
    with pytest.raises(ReportJobsError, match="report_jobs.verdict: list the class's job names"):
        resolve_classes({"report_jobs": {k: v for k, v in jobs.items() if k != "verdict"}})
    with pytest.raises(ReportJobsError, match="unknown job 'no_such_job'"):
        resolve_classes({"report_jobs": {**jobs, "brief": ["no_such_job"]}})
    with pytest.raises(ReportJobsError, match="in pipeline order"):
        resolve_classes({"report_jobs": {**jobs, "analyst_report": ["analyst_rules", "report_written"]}})
    with pytest.raises(ReportJobsError, match="no such report class"):
        resolve_classes({"report_jobs": {**jobs, "no_such_class": ["report_written"]}})
    assert [j.name for j in class_jobs("verdict")] == ["parse", "route"]


@pytest.mark.parametrize("edit, said", [
    ({"analyst_report": ["report_written", "analyst_rules"]}, "analyst_report: the class always holds "
                                                             "citations_evidence, citations_lineage, citations_resolve"),
    ({"analyst_report": []}, "analyst_report: the class always holds"),
    ({"brief": []}, "brief: the class always holds brief_handles"),
    ({"verdict": ["verdict_written"]}, "verdict: the class always holds verdict_rules"),
    ({"brief": ["report_written", "brief_handles", "reviewer_rules"]},
     "job 'reviewer_rules' is written for reviewer_report, not brief"),
    ({"tool_request": ["brief_handles", "depends_on_links"]}, "job 'depends_on_links' is written for tool_brief"),
    ({"literature_report": ["report_written", "figures_in_catalog", "citations_resolve", "citations_evidence",
                            "librarian_rules"]}, "job 'figures_in_catalog' is written for analyst_report"),
    ({"reviewer_report": ["report_written", "citations_resolve", "citations_evidence", "analyst_rules",
                          "reviewer_rules"]}, "job 'analyst_rules' is written for analyst_report, not reviewer_report"),
], ids=["analyst without its citation jobs", "analyst with none", "brief without its handles", "verdict without rules",
        "a route job on a brief", "a tool brief's job on a request", "a write job on the librarian's editor",
        "another role's rules"])
def test_a_class_keeps_its_invariant_jobs_and_holds_only_jobs_written_for_it(edit, said):
    """Review RC0ab 1: the §9.3 invariants live in configuration with a floor no file can lower, and a job
    on a report it cannot read is refused at launch, never a fault mid-turn."""
    with pytest.raises(ReportJobsError, match=re.escape(said)):
        resolve_classes({"report_jobs": {**repo_report_jobs(), **edit}})


def test_a_run_binds_its_lists_and_a_mid_run_edit_of_the_file_changes_no_job(tmp_path, monkeypatch):
    """Review RC0ab 3: each run binds its launch's lists until it ends; outside a run the file is read at
    each use, so a later launch sees its own file."""
    import yaml

    from auto_research.agents import report_jobs
    from auto_research.config_paths import CONFIG_DIR_ENV

    config = tmp_path / "config"
    config.mkdir()
    jobs = repo_report_jobs()
    (config / "orchestration.yaml").write_text(yaml.safe_dump({"report_jobs": jobs}))
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    report_jobs.bind(jobs, "r1")
    try:
        (config / "orchestration.yaml").write_text(yaml.safe_dump({"report_jobs": {}}))
        assert [j.check.__name__ for j in class_jobs("brief")] == ["report_written", "brief_handles"]
        assert report_jobs.bound_classes()["brief"] == ["report_written", "brief_handles"]
        with pytest.raises(RuntimeError, match="differ from those run"):
            report_jobs.bind({**jobs, "tool_request": ["report_written", "brief_handles"]}, "r2")
    finally:
        report_jobs.release("r1")
    assert report_jobs.bound_classes() is None
    with pytest.raises(ReportJobsError, match="brief: list the class's job names"):
        class_jobs("brief")  # the file, broken now, is read again


# ── resolve: absent and out-of-scope handles are worded apart ─────────────────────────────────


def test_an_absent_handle_is_a_resolve_problem_and_one_outside_the_scope_an_evidence_problem(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    peer = store.mint(source="analyst_worker_1", kind="result", produced_by="research_toolkit.demo_utils.fit",
                      toolkit_commit=RECORDED_COMMIT, data="PD = 4.0")
    scope = ScopedLookup(store, own_source="analyst_worker_0")
    absent = check_bindings("PD {{analyst_worker_0:r9}}.", scope, label="finding 1")
    assert absent.by_job("resolve") == ["finding 1, line 1:4: cites analyst_worker_0:r9, which is not a receipt of "
                                        "this run. Copy each handle exactly as a tool result or report shows it."]
    outside = check_bindings(f"PD {{{{{peer.handle}}}}}.", scope, label="finding 1")
    assert outside.by_job("evidence") == [f"finding 1, line 1:4: cites {peer.handle}, which is not a receipt you can cite."]
    assert not outside.by_job("resolve")


# ── resolve: a brief's records and the tools a link depends on ────────────────────────────────


class _Records:
    """A unit's view of the store's records (``store.records.StoreRecords``' ``version_problem``)."""

    def __init__(self, held=()):
        self.held = set(held)

    def version_problem(self, argument, record):
        return None if record["key"] in self.held else f"argument {argument}: no such version"


def _spec_brief(**fields):
    return BriefReport(id="spec1", value=ToolSpec.model_validate({**_link(0), **fields}))


def test_a_brief_naming_a_record_the_store_lacks_is_refused_at_turn_end_by_its_line(tmp_path):
    _, workspace, cycle = _lead(tmp_path)
    cycle.briefs["spec1"] = _spec_brief(validation_data=[RECORD, {**RECORD, "key": "k/s/b.dat"}])
    turn = UnitTurn(report=workspace, records=_Records(held={"k/s/a.dat"}))
    problems = [p for p in _run(turn_problems(None, turn)) if p.job == "resolve"]
    assert [p.report for p in problems] == ["spec1"]
    assert problems[0].text.startswith("# validation_data line 2: store 'db' holds no version 'v1' of data/k/s/b.dat")
    # A unit holding no store keys reads nothing there (the CI pipeline checks every record).
    assert not [p for p in _run(turn_problems(None, UnitTurn(report=workspace))) if "validation_data" in p.text]


def test_a_brief_naming_a_record_the_human_retired_reads_the_stores_words(tmp_path):
    """A record of a product the human retired is refused with the store's own text (when and why,
    ``StoreRecords.version_problem``'s ``RetiredText``), not as a version the store lacks."""
    from auto_research.store.records import RetiredText

    class _Retired(_Records):
        def version_problem(self, argument, record):
            return RetiredText(f"argument {argument}: db data/{record['key']} version v1 was retired by the "
                               "human on 2026-11-30: superseded; read another product")

    _, workspace, cycle = _lead(tmp_path)
    cycle.briefs["spec1"] = _spec_brief(validation_data=[RECORD])
    problems = [p for p in _run(turn_problems(None, UnitTurn(report=workspace, records=_Retired())))
                if p.job == "resolve"]
    assert [p.text.splitlines()[0] for p in problems] == [
        "# validation_data line 1: db data/k/s/a.dat version v1 was retired by the human on 2026-11-30: "
        "superseded; read another product."]


def test_a_store_that_does_not_answer_the_record_check_is_a_run_incident(tmp_path, monkeypatch):
    """The S3 half of the check through production's ``StoreRecords``: its gateway's port is closed
    (botocore's transport error once its one attempt is spent); its catalog half (``retired``, a
    Postgres this tier lacks) is stood in, answering that nothing is retired: that half's outage is the
    worker test below, through production's ``retired``."""
    from auto_research import env
    from auto_research.store.records import StoreRecords

    _, workspace, cycle = _lead(tmp_path)
    cycle.briefs["spec1"] = _spec_brief(validation_data=[RECORD])
    view = _silent_store_view(tmp_path, monkeypatch)
    timeouts = env.runtime_timeouts
    monkeypatch.setattr(env, "runtime_timeouts", lambda: timeouts()._replace(store_s3_attempts=1))
    monkeypatch.setattr(StoreRecords, "retired", lambda self, *args, **kwargs: None)
    with pytest.raises(StoreUnreachable, match=r"the check of db data/k/s/a\.dat \(EndpointConnectionError") as raised:
        _run(turn_problems(None, UnitTurn(report=workspace, records=view)))
    assert isinstance(raised.value, RunIncident)
    fault = HarnessFault(agent="analyst_lead", action="run_cycle", cause=raised.value, tool="turn_end")
    assert fault.account_wide  # the run stops; a shell resume restarts it (two failure scopes)
    from auto_research.units.unit import failure_data, recorded_failure

    assert recorded_failure(failure_data(fault)).account_wide  # and a resume reads it as the run's
    assert not HarnessFault(agent="a", action="b", cause=TypeError("ours")).account_wide


@pytest.mark.parametrize("status", [403, 400])
def test_a_store_that_answers_with_a_refusal_is_no_run_incident(tmp_path, status):
    """Review RC0cd F6: only a store that does not answer (botocore's transport error: no connection, a
    timeout) or fails (a 5xx after botocore's retries; main's ruling, review F1) stops the run; a refusal
    it answered (a 4xx), or our own bug, stays what it is."""
    from botocore.exceptions import ClientError

    class _Refusing(_Records):
        def version_problem(self, argument, record):
            raise ClientError({"Error": {"Code": str(status)}, "ResponseMetadata": {"HTTPStatusCode": status}},
                              "HeadObject")

    _, workspace, cycle = _lead(tmp_path)
    cycle.briefs["spec1"] = _spec_brief()
    with pytest.raises(ClientError) as raised:
        _run(turn_problems(None, UnitTurn(report=workspace, records=_Refusing())))
    assert not isinstance(raised.value, RunIncident)

    from botocore.exceptions import EndpointConnectionError

    for outage in (EndpointConnectionError(endpoint_url="http://127.0.0.1:1"),  # no answer
                   ClientError({"Error": {"Code": "503"}, "ResponseMetadata": {"HTTPStatusCode": 503}},
                               "HeadObject")):  # the store failing

        class _Busy(_Records):
            def version_problem(self, argument, record, outage=outage):
                raise outage

        with pytest.raises(StoreUnreachable):
            _run(turn_problems(None, UnitTurn(report=workspace, records=_Busy())))


def test_a_toolkit_whose_branch_does_not_read_is_an_infrastructure_fault_not_an_uncommitted_tool(tmp_path):
    """Review RC0cd F8."""
    from auto_research import toolkit_contract

    contract = toolkit_contract.ToolkitContract(
        name="research_toolkit", root=tmp_path / "nowhere", template_package="demo_utils",
        authoring_branch="ai", default_env="demo")
    with pytest.raises(toolkit_contract.ToolkitUnreadable, match="does not read"):
        toolkit_contract.committed_tools(contract)


def test_a_link_depending_on_a_tool_names_one_committed_to_the_target_toolkit(tmp_path):
    from auto_research import toolkit_contract
    from tests.fixtures.toolkit import TOOL_NAME, TOOLKIT_NAME, build_toolkit

    root = build_toolkit(tmp_path / "tk", env_base="astropy")
    contract = toolkit_contract.ToolkitContract(
        name=TOOLKIT_NAME, root=root, template_package="demo_utils", authoring_branch="ai", default_env="demo")
    _, workspace, cycle = _lead(tmp_path)
    cycle.briefs["spec1"] = _spec_brief(depends_on=[{"tool": TOOL_NAME}, {"tool": "not_yet_written"}])
    # The target is the turn's, its unit's grant (row K1); a turn naming depends_on tools without one
    # is a wiring fault, raised, never passed as checked.
    with pytest.raises(RuntimeError, match="no coding-pipeline target"):
        _run(turn_problems(None, UnitTurn(report=workspace)))
    problems = [p.text for p in _run(turn_problems(None, UnitTurn(report=workspace, pipeline_target=contract)))
                if p.job == "resolve"]
    assert problems == ['# depends_on line 2: {"tool": "not_yet_written"} is not a tool committed to '
                        'research_toolkit; name a committed tool as its manifest names it, or an earlier link '
                        'of this chain as {"link": "spec<n>"}.']
    # What the checkout holds uncommitted is not a committed tool.
    manifest = root / "demo_utils" / "skills" / "__init__.py"
    manifest.write_text(manifest.read_text().replace(TOOL_NAME, "not_yet_written"))
    assert "not_yet_written" not in toolkit_contract.committed_tools(contract)
    subprocess.run(["git", "-C", str(root), "commit", "-qam", "rename"], check=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"})
    assert "not_yet_written" in toolkit_contract.committed_tools(contract)


# ── ruling 1: a tool brief states its signature and returns ────────────────────────────────────


def test_every_tool_brief_writes_its_arguments_and_returns_and_none_is_an_explicit_empty_list(tmp_path):
    bare = {k: v for k, v in _link(0).items() if k not in ("arguments", "returns")}
    with pytest.raises(ValidationError, match="arguments"):
        ToolSpec.model_validate(bare)
    with pytest.raises(ValidationError, match="returns"):
        AnalystToolRequest(science_context="c", expected_behavior="b", proposed_tool_name="t",
                           arguments=[{"name": "x", "kind": "parameter"}])
    provider, _, _ = _lead(tmp_path)
    provider.report_workspace.brief_ids = ("tool_request",)
    out = _run(provider.execute(WRITE_REPORT_TOOL, {"report": "tool_request", "content": (
        "# proposed_tool_name\nfold\n# science_context\nc\n# expected_behavior\nb\n")}))
    assert out.is_error and ("brief tool_request · parse:\n  - the brief does not validate: # arguments is not "
                             "written; this brief needs it, with the line [] when there is none.") in out.text
    # A tool taking no argument (user ruling 2026-11-24, F9a): the block written as [], kept as written.
    out = _run(provider.execute(WRITE_REPORT_TOOL, {"report": "tool_request", "content": (
        "# proposed_tool_name\nfold\n# science_context\nc\n# expected_behavior\nb\n# arguments\n[]\n"
        '# returns\n{"key": "y"}\n')}))
    assert not out.is_error, out.text
    brief = provider.report_workspace.briefs["tool_request"]
    assert brief.value.arguments == [] and "# arguments\n[]\n" in brief.document()
    assert ToolSpec.model_validate({**_link(0), "arguments": []}).arguments == []


# ── ruling 6: the links a link builds on, shown as they stand ─────────────────────────────────


def test_the_links_a_link_builds_on_are_shown_to_its_coder_and_colead_as_they_stand():
    from auto_research.sandbox.merge_flow import _initial_message

    spec1, spec2 = _spec_brief(), BriefReport(id="spec2", value=ToolSpec.model_validate(
        {**_link(1), "depends_on": [{"link": "spec1"}]}))
    briefs = {"spec1": spec1, "spec2": spec2}
    spec1.lock("link_end")
    assert dependency_states(spec2, briefs) == ["spec1: not committed"]
    seed = _initial_message(spec2.value, "ctx", dependency_states(spec2, briefs))
    assert "## The links this one builds on, as they stand\n- spec1: not committed\n" in seed
    spec1.locked_by = "commit"
    assert dependency_states(spec2, briefs) == ["spec1: committed"]
    assert "builds on" not in _initial_message(spec1.value, "ctx", dependency_states(spec1, briefs))


def test_the_colead_reads_the_states_beside_the_brief(tmp_path):
    from auto_research.agents.roles import AnalystColeadAgent
    from auto_research.schemas import GateReport
    from tests.test_review import _PASSING_JOBS

    seen = {}

    class _Colead(AnalystColeadAgent):
        async def _file_verdict(self, payload, tools):
            seen.update(payload)
            return None

    _run(_Colead(model=object(), prompt="p").review_tool(
        ToolSpec.model_validate(_link(1)), diff="", tools=None,
        gate=GateReport(passed=True, reason="", jobs=_PASSING_JOBS),
        dependencies=["spec1: not committed"]))
    assert seen["links_this_builds_on"] == ["spec1: not committed"]


# ── ruling 4: {{h#/$args/<name>}} is what call h was given, any argument ─────────────────────


def test_a_value_given_to_a_call_is_a_resolve_reference_for_any_argument(tmp_path):
    from auto_research.provenance.bindings import render_values
    from auto_research.provenance.refs import RefError, point

    from auto_research.provenance.calls import canonical_args

    store = ReceiptStore(tmp_path / "receipts")
    args = {"obsid": "01002901", "band": [2, 8], "cl": {"value": 0.99, "reason": "r"}}
    store.put_blob(canonical_args(args))  # as the runtime stores a call's arguments (provenance.capture)
    returned = store.put_blob(json.dumps({"pd": 4.0213}))[1]
    call = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.demo_utils.fit",
                      toolkit_commit=RECORDED_COMMIT, data=json.dumps({"pd": 4.0213}), args=args,
                      returned_sha256=returned)
    failed = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.demo_utils.fit",
                        toolkit_commit=RECORDED_COMMIT, data=json.dumps({"pd": 4.0213}), args=args,
                        returned_sha256=returned, failed=True)
    scope = ScopedLookup(store, own_source="analyst_worker_0")
    text = (f"ObsID {{{{{call.handle}#/$args/obsid}}}} in {{{{{call.handle}#/$args/band/0}}}}-"
            f"{{{{{call.handle}#/$args/band/1}}}} keV at {{{{{call.handle}#/$args/cl}}}}.")
    checked = check_bindings(text, scope)
    assert checked.problems == []  # a setting resolves
    # A flagged receipt describes, never grounds: what its call was given is refused too (main's call,
    # value boxes row 4, 2026-11-28).
    given_to_failed = check_bindings(f"ObsID {{{{{failed.handle}#/$args/obsid}}}}.", scope)
    assert given_to_failed.by_job("evidence") and "marked failed" in given_to_failed.problems[0]
    assert render_values(text, scope).startswith(f"ObsID ⟦choice 01002901 {call.handle}#/$args/obsid⟧ in ⟦choice 2 ")
    missing = check_bindings(f"{{{{{call.handle}#/$args/nope}}}}", scope)
    assert missing.by_job("resolve") and "its call took no argument 'nope'" in missing.problems[0]
    # A value passed into a call by reference keeps the flag rule (review RC0cd F1): a synthetic result
    # does not reach a claim through a later call's arguments.
    parent = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.demo_utils.fit",
                        toolkit_commit=RECORDED_COMMIT, data=json.dumps({"pd": 4.0213}),
                        returned_sha256=returned, flags=["synthetic"])
    passed = {"x": {"$ref": f"{parent.handle}#/pd"}}
    store.put_blob(canonical_args(passed))
    child = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.demo_utils.fit",
                       toolkit_commit=RECORDED_COMMIT, data="ok", args=passed, parents=[parent.handle])
    laundered = check_bindings(f"PD = {{{{{child.handle}#/$args/x}}}} %.", scope)
    assert laundered.by_job("evidence") and "synthetic" in laundered.problems[0], laundered.problems
    flagged = check_bindings(f"PD {{{{{failed.handle}#/pd}}}}.", scope)
    assert flagged.by_job("evidence") and "marked failed" in flagged.problems[0]  # a returned value still grounds nothing
    with pytest.raises(RefError, match="typed with no reason and no reference"):
        point(store, call.handle, "/$args/obsid")  # passed into another call, a setting stays refused
    from auto_research.report.render import render_report
    from auto_research.schemas import ReviewerReport

    report = ReviewerReport(rationale="r", title="T", key_findings=["k"],
                            sections=[{"heading": "H", "body": "b"}],
                            abstract=f"ObsID {{{{{call.handle}#/$args/obsid}}}} was folded.")
    rendered = render_report(report, store, tmp_path / "report", run_id="r1")
    assert rendered.problems == []
    assert "ObsID \\arChoice{01002901}~\\protect\\hyperlink" in rendered.tex_path.read_text()  # its box, then the call


# ── review RC0cd F3, F4: a store outage at a record check stops the run, driven ────────────────


def _silent_store_view(tmp_path, monkeypatch, run_id="r1"):
    """A unit's view of the store's records (production's ``StoreRecords`` and its admin client) over a
    declared store whose gateway and catalog do not answer: their ports are claimed and nothing listens
    there (the network edge, faked by absence)."""
    from auto_research import env
    from auto_research.store.config import stores
    from auto_research.store.records import StoreRecords
    from tests.ports import free_ports

    s3, iam, catalog = free_ports(3)
    for name in ("RC0_S3_KEY", "RC0_S3_SECRET", "RC0_CATALOG"):
        monkeypatch.setenv(name, "stand-in")
    (store,) = stores({"stores": [{
        "name": "db", "kind": "local", "root": str(tmp_path / "store"), "state_dir": str(tmp_path / "store.d"),
        "socket_dir": str(tmp_path / "store.run"), "ports": {"s3": s3, "iam": iam, "catalog": catalog},
        "buckets": ["data"],
        "admin_env": {"s3_access_key": "RC0_S3_KEY", "s3_secret_key": "RC0_S3_SECRET",
                      "catalog_password": "RC0_CATALOG"},
    }]})
    real = env.runtime_timeouts  # one catalog attempt: the outage, not the wait, is under test
    monkeypatch.setattr(env, "runtime_timeouts", lambda: real()._replace(store_catalog_retry_s=1e-9))
    return StoreRecords(agent="analyst_worker_0", run=run_id, stores=[store])


class _RequestingAdapter:
    """A worker's model: runs a tool, writes its report and a tool_request brief naming a store record,
    then calls turn_end (the provider's network, scripted)."""

    def __init__(self):
        self.step = 0

    async def call(self, messages, config, **kwargs):
        from auto_research.models.types import ModelResponse, ToolCall

        self.step += 1
        if self.step == 1:
            return ModelResponse(content="", stop="tool_use", tool_calls=[ToolCall(id="t1", name="tk_load", arguments={})])
        if self.step == 2:
            request = ("# proposed_tool_name\nfold\n# science_context\nc\n# expected_behavior\nb\n"
                       '# arguments\n{"name": "x", "kind": "parameter"}\n# returns\n{"key": "y"}\n'
                       f"# validation_data\n{json.dumps(RECORD)}\n")
            return ModelResponse(content="", stop="tool_use", tool_calls=[
                ToolCall(id="t2", name="write_report", arguments={"content": (
                    "# summary\nthe fit needs a tool\n# status\nfailed\n# figures\n- [self:1]\n")}),
                ToolCall(id="t3", name="write_report", arguments={"report": "tool_request", "content": request}),
            ])
        return ModelResponse(content="", stop="tool_use", tool_calls=[
            ToolCall(id="t4", name="turn_end", arguments={"summary": "filed"})])


@pytest.mark.slow  # the store client's own retries against a port nothing answers
def test_a_store_outage_at_a_workers_record_check_ends_its_turn_as_a_run_incident(tmp_path, monkeypatch):
    """F3 + F4: a worker's turn_end checks its tool_request's record through production's store view; the
    gateway does not answer, so the turn ends as a run incident (an account-wide ``HarnessFault``), which the
    spawn registry hands to the run as its stop, never to the parent as the child's outcome
    (``units.spawn``; step 6a row S: no graph)."""
    from tests.test_provider_containment import _events, _monitor, _worker

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))
    monitor = _monitor(tmp_path)
    worker = _worker(tmp_path, _RequestingAdapter(), 0, monitor)
    worker.store_records = _silent_store_view(tmp_path, monkeypatch)
    with pytest.raises(HarnessFault) as raised:
        _run(worker.run_brief("q", sender="analyst_lead"))
    assert raised.value.account_wide and isinstance(raised.value.cause, StoreUnreachable)
    assert "did not answer the check of db data/k/s/a.dat" in str(raised.value.cause)
    (fault,) = _events(monitor, "analyst.brief.harness_fault")
    assert fault.data.get("tool") == "turn_end"


@pytest.mark.slow
def test_a_store_outage_at_the_check_before_a_submission_stops_the_leads_cycle(tmp_path, monkeypatch):
    """F4: the lead's ``submit_for_review`` runs its link's brief jobs first (a commit locks the brief);
    the store does not answer, so the lead's turn ends as a run incident and nothing is submitted."""
    from tests.test_chain_advance import CHAIN, FINISH, SUBMIT, _cycle

    view = _silent_store_view(tmp_path, monkeypatch)

    def silent(lead, model):
        lead.store_records = view

    with pytest.raises(HarnessFault) as raised:
        _cycle(tmp_path, monkeypatch, [[CHAIN], [SUBMIT], *FINISH], verdicts=[True], setup=silent)
    assert raised.value.account_wide and isinstance(raised.value.cause, StoreUnreachable)
    assert raised.value.tool == "submit_for_review"


# ── evidence: the lineage job (value boxes row 6) ─────────────────────────────────────────────


def test_every_result_class_and_the_answer_hold_the_lineage_job_right_after_the_evidence_job():
    """``citations_lineage`` is listed for every result class and the answer, after
    ``citations_evidence``, in the ``evidence`` group; no file drops it, and no brief holds it."""
    from auto_research.agents.report_jobs import ANSWER_CLASS, BRIEF_CLASSES, RESULT_CLASSES, required_jobs

    jobs = repo_report_jobs()
    for name in (*RESULT_CLASSES, ANSWER_CLASS):
        listed = jobs[name]
        assert listed.index("citations_lineage") == listed.index("citations_evidence") + 1, name
        assert "citations_lineage" in required_jobs(name)
        lineage = class_jobs(name)[listed.index("citations_lineage")]
        assert (lineage.name, lineage.stage, lineage.check.__name__) == ("evidence", "turn_end", "citations_lineage")
        with pytest.raises(ReportJobsError, match=f"report_jobs.{name}: the class always holds citations_lineage"):
            resolve_classes({"report_jobs": {**jobs, name: [j for j in listed if j != "citations_lineage"]}})
    for name in (*BRIEF_CLASSES, "job", "verdict"):
        assert "citations_lineage" not in jobs[name] and "citations_lineage" not in required_jobs(name)
    with pytest.raises(ReportJobsError, match="job 'citations_lineage' is written for analyst_report, answer, literature_report"):
        resolve_classes({"report_jobs": {**jobs, "brief": [*jobs["brief"], "citations_lineage"]}})



def test_an_evidence_value_whose_chain_reaches_no_store_object_is_refused_naming_it(tmp_path):
    """At ``turn_end`` the lineage job walks each evidence citation's chain: a result whose call read a
    stored object, and one whose parent's did, are accepted; a result that read none is refused under
    ``result · evidence``, named as written with the fix; a paper value and a whole-receipt cite are
    not walked. Once the unit cites only values whose chain reaches the store, the turn ends."""
    store = ReceiptStore(tmp_path / "receipts")
    fit = "research_toolkit.demo_utils.fit"

    def mint(data, **fields):
        return store.mint(source="analyst_lead", kind="result", produced_by=fit, toolkit_commit=RECORDED_COMMIT,
                          data=data, **fields)

    unread = mint("PD = 4.0213 %")
    read = mint("PD = 3.1 %", inputs=[store_read()])
    derived = mint("ratio = 0.7718", parents=[read.handle])
    paper = store.mint(source="lib", kind="paper", produced_by="read_paper", data=b"%PDF-1.4 a paper",
                       title="A paper")
    provider, workspace, _ = _lead(tmp_path, store)
    workspace.receipts.admit([paper.handle])
    cited = (f'- PD {{{{{read.handle} "PD = 3.1 %"}}}}, ratio {{{{{derived.handle} "ratio = 0.7718"}}}}.\n'
             f'- The paper gives {{{{{paper.handle} "2.5" Table 1}}}}; the first fit is {{{{{unread.handle}}}}}.\n')
    unread_finding = f'- PD {{{{{unread.handle} "PD = 4.0213 %"}}}}.\n'
    _run(provider.execute(WRITE_REPORT_TOOL, {"content": (
        "# summary\nAdjudicated.\n# status\nsucceeded\n# findings\n" + cited + unread_finding)}))
    refused = _run(provider.execute("turn_end", {"summary": "s"}))

    assert refused.is_error and "result · evidence:" in refused.text, refused.text
    assert (f'finding 3, line 1:4: {{{{{unread.handle} "PD = 4.0213 %"}}}} is evidence from fit, and its chain '
            "reaches no store object: fit, and every call whose result it took, read no store record and wrote "
            "none. Rest the claim on a value whose chain reaches the store: an analyst runs a tool") in refused.text
    assert f"cite it whole as {{{{{unread.handle}}}}}." in refused.text
    for handle in (read.handle, derived.handle, paper.handle):
        assert handle not in refused.text
    _run(provider.execute("edit_report", {"old_string": unread_finding, "new_string": ""}))
    accepted = _run(provider.execute("turn_end", {"summary": "s"}))
    assert not accepted.is_error, accepted.text


def test_the_lineage_refusal_names_each_place_as_written_and_leaves_a_refused_citation_to_its_own_job(tmp_path):
    """Review F2, F3: a citation written ``self:`` is named as written, at each place it stands (field,
    line and column), so the refusal's text is the one to edit; a citation the citation pass refused
    (a misquote, a receipt outside the unit's scope) is named once, by that job, and the lineage walk
    waits for the next ``turn_end``."""
    store = ReceiptStore(tmp_path / "receipts")
    fit = "research_toolkit.demo_utils.fit"
    own = store.mint(source="analyst_lead", kind="result", produced_by=fit, toolkit_commit=RECORDED_COMMIT,
                     data="PD = 4.0213 %")
    peer = store.mint(source="analyst_worker_1", kind="result", produced_by=fit, toolkit_commit=RECORDED_COMMIT,
                      data="PD = 5.5 %")
    misquoted = store.mint(source="analyst_lead", kind="result", produced_by=fit, toolkit_commit=RECORDED_COMMIT,
                           data="PD = 6.25 %")
    provider, _, _ = _lead(tmp_path, store)
    mine = f'{{{{self:{own.handle.split(":")[1]} "PD = 4.0213 %"}}}}'
    _run(provider.execute(WRITE_REPORT_TOOL, {"content": (
        f"# summary\nWe find {mine}.\n# status\nsucceeded\n# findings\n"
        f"- Again,\n  {mine}.\n- The peer {{{{{peer.handle} \"PD = 5.5 %\"}}}}.\n"
        f'- Misquoted {{{{{misquoted.handle} "PD = 6.5 %"}}}}.\n')}))
    refused = _run(provider.execute("turn_end", {"summary": "s"}))

    lineage = [line for line in refused.text.splitlines() if "its chain reaches no store object" in line]
    assert [line.split(" is evidence")[0] for line in lineage] == [
        f"  - summary, line 1:9: {mine}", f"  - finding 1, line 2:1: {mine}"], refused.text
    assert peer.handle in refused.text and misquoted.handle in refused.text  # their own jobs name them
    assert not [line for line in lineage if peer.handle in line or misquoted.handle in line]


def test_a_value_computed_only_from_choices_is_a_choice_the_lineage_job_lets_stand(tmp_path):
    """User ruling 6 (2026-11-28): a value a tool computed only from chosen inputs (typed parameters,
    declared defaults, ``$ref`` values of such calls; no store read, no file) is a choice, so the
    lineage job lets it stand at ``turn_end``; a value of the same tool read from a file the store did
    not hand out keeps its evidence box and is refused, and a peer reads the first as a choice.
    Receipts minted through ``guard_toolkit_call`` (``tests.test_value_boxes``)."""
    from auto_research.provenance.bindings import render_values
    from tests.fixtures.reach import close_openers
    from tests.test_value_boxes import UNIT, _Unit

    unit = _Unit(tmp_path)
    try:
        unit.backend.returns["model"] = {"$stdout": "measured", "/flux": "measured"}
        unit.backend.answers["model"] = lambda sent: {"stdout": "flux = 4.25", "flux": 4.25}
        unit.backend.answers["scale"] = lambda sent: {"value": 8.5}
        model = unit.call("model", {"threshold": {"value": 2.0, "reason": "the brief's cut"}}).handle
        scaled = unit.call("scale", {"ratios": {"$ref": f"{model}#/flux"}}).handle
        loose = unit.cwd / "loose.csv"
        loose.write_text("a,b\n1,2\n", encoding="utf-8")
        on_file = unit.call("model", {"csv_path": str(loose)}).handle
    finally:
        close_openers()
    provider, workspace, _ = _lead(tmp_path, unit.store, source=UNIT)
    chosen = f"- The model gives {{{{{model}#/flux}}}}, scaled {{{{{scaled}#/value}}}}.\n"
    loose_finding = f"- The file gives {{{{{on_file}#/flux}}}}.\n"
    _run(provider.execute(WRITE_REPORT_TOOL, {"content": (
        "# summary\nAdjudicated.\n# status\nsucceeded\n# findings\n" + chosen + loose_finding)}))
    refused = _run(provider.execute("turn_end", {"summary": "s"}))

    assert refused.is_error and "result · evidence:" in refused.text, refused.text
    assert f"{{{{{on_file}#/flux}}}} is evidence from model, and its chain reaches no store object" in refused.text
    assert model not in refused.text and scaled not in refused.text
    _run(provider.execute("edit_report", {"old_string": loose_finding, "new_string": ""}))
    accepted = _run(provider.execute("turn_end", {"summary": "s"}))
    assert not accepted.is_error, accepted.text
    assert render_values(chosen, unit.store) == (
        f"- The model gives ⟦choice 4.25 {model}#/flux⟧, scaled ⟦choice 8.50 {scaled}#/value⟧.\n")


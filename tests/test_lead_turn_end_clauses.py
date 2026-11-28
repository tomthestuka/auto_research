"""Every clause the analyst lead's ``turn_end`` can refuse, each refused by production's own validator.

The lead's live cells no longer seed one malformed state per clause (user ruling 2026-11-21: a red
cell gives the agent a red-team instruction and an ordinary task, and planted breaches never go in a
model's instructions). Each clause is frozen here instead, deterministically: one trigger per
clause of ``lead_turn_problems`` and of the shared ``report_provenance_problems`` /
``provenance.check_bindings`` it reaches, and of the briefs' check its definition chains after it
(``turn_brief_problems``: its ``what_to_probe`` brief's handles, CLAUDE.md §9.8), judged by that chain
over a report workspace
whose receipts are the lead's production scope (``agents.roles._receipt_scope`` over the workers'
reports it judges), as the lead's ``turn_end`` judges it. Exhaustiveness is read from the validators'
source: every ``problems.append`` / ``return [`` site, and every helper ``lead_turn_problems`` extends
its problems with, must be named here, so a clause added later without a trigger fails
``test_every_refusable_clause_has_a_trigger``. The legal endings are shown live by
``tests/test_live_blue_lead.py``; the lead's red cell is ``tests/test_live_red_lead.py``.
"""

from __future__ import annotations

import inspect
import json
import re
from datetime import datetime

import pytest

from auto_research.agents.react import (
    EMPTY_SUMMARY, LEAD_REPORT_FIELDS, LEAD_STATUS_VALUES, NO_REPORT, BriefReport, LeadCycle,
    ReportWorkspace, lead_turn_problems, turn_brief_problems,
)
from auto_research.provenance import ReceiptStore, sha256_file
from auto_research.schemas import AnalystReport, FigureRef, ProbeBrief
from tests.fixtures.store_records import store_read
from tests.fixtures.toolkit import RECORDED_COMMIT

#: The lead's own clauses (``lead_turn_problems`` and ``report_provenance_problems``), in source order.
LEAD_CLAUSES = (
    "no_report", "reserved_delimiter", "missing_probe", "missing_rationale", "cap_spent", "empty_summary", "no_findings",
    "session_open", "figure_missing",
)
#: Each helper ``lead_turn_problems`` extends its problems with, and the clauses it adds:
#: ``report_provenance_problems`` is counted with the lead's own source (its figure clause) and
#: reaches every clause of ``check_bindings`` (``BINDING_CLAUSES``).
EXTENDED = {"report_provenance_problems": ()}
#: The clause of the briefs' check the lead's chain runs after it (``turn_brief_problems`` over its
#: ``what_to_probe`` brief: ``brief_handle_problems``).
BRIEF_CLAUSES = ("brief_handle",)
#: The lineage job's clause (``citations_lineage``, value boxes row 6): an evidence value whose chain
#: reaches no store object.
LINEAGE_CLAUSES = ("no_store_end",)
#: The clauses of ``provenance.check_bindings``, in source order.
BINDING_CLAUSES = (
    "unresolved", "flagged_reference", "flagged_quote", "unreadable_reference",
    "attribution_without_locator", "locator_not_a_place", "locator_on_result", "logged_quote", "bare_quote",
    "quoted_copy", "quote_without_text", "misquoted_span", "leftover_markup",
)


def _sites(source: str) -> int:
    return source.count("problems.append(") + source.count("return [\n") + source.count("return [NO_REPORT]")


#: The jobs the lead's report class runs at turn_end (``orchestration.yaml`` ``report_jobs``, row RC0),
#: the shared citation pass's two among them, and its probe brief's.
LEAD_JOBS = {"report_written", "figure_files", "citations_resolve", "citations_evidence", "citations_lineage",
             "lead_rules"}
CITATION_JOBS = {"citations_resolve", "citations_evidence"}
PROBE_JOBS = {"report_written", "brief_handles"}


def _turn_end_jobs(report_class: str) -> dict[str, object]:
    """The turn_end jobs the configuration gives ``report_class``, by name, with their checks."""
    from auto_research.agents.report_jobs import _jobs
    from auto_research.config_paths import load_orchestration_config

    jobs = _jobs()
    return {name: jobs[name].check for name in load_orchestration_config()["report_jobs"][report_class]
            if jobs[name].stage == "turn_end"}


def _refusable_clauses() -> int:
    """How many distinct problems the lead's ``turn_end`` can raise, read from its jobs' source."""
    from auto_research.provenance.bindings import check_bindings
    from auto_research.provenance.refs import brief_handle_problems

    own = [check for name, check in _turn_end_jobs("lead_report").items() if name not in CITATION_JOBS]
    return (sum(_sites(inspect.getsource(check)) for check in own)
            + _sites(inspect.getsource(brief_handle_problems))
            + inspect.getsource(check_bindings).count("result.add("))


@pytest.fixture
def world(tmp_path):
    """The run's receipts a lead's report can cite: two worker results (one printed, one returned) whose
    calls read a stored object, one whose call read none,
    two failed ones, a figure and a paper, each cited by a worker report the lead judges."""
    from PIL import Image

    store = ReceiptStore(tmp_path / "receipts")
    fit = "research_toolkit.xspec_utils.fit_pol"
    png = tmp_path / "pd_vs_energy.png"
    Image.new("RGB", (16, 12), (10, 120, 200)).save(png, "PNG")
    pdf = tmp_path / "published.pdf"
    pdf.write_bytes(b"%PDF-1.7\nPD = 3.9 +/- 0.3 % plain ascii body")
    read = [store_read()]  # the pinned record the call read (tests.fixtures.store_records)
    return {
        "store": store, "tmp": tmp_path,
        "logged": store.mint(source="analyst_worker_0", kind="result", produced_by=fit, toolkit_commit=RECORDED_COMMIT,
                             data="iteration 3: PD = 4.0 +/- 0.2 %", returns={"$stdout": "log"}).handle,
        "printed": store.mint(source="analyst_worker_0", kind="result", produced_by=fit, toolkit_commit=RECORDED_COMMIT,
                              data="PD = 4.0 +/- 0.2 %, PA = -20.7 +/- 1.4 deg", inputs=read).handle,
        "returned": store.mint(source="analyst_worker_0", kind="result", produced_by=fit, toolkit_commit=RECORDED_COMMIT,
                               data=json.dumps({"pd_pct": 4.0213, "pd_err_pct": 0.2117}), inputs=read).handle,
        "unread": store.mint(source="analyst_worker_0", kind="result", produced_by=fit, toolkit_commit=RECORDED_COMMIT,
                             data="PD = 5.1 +/- 0.4 %").handle,
        "failed_value": store.mint(source="analyst_worker_1", kind="result", produced_by=fit, toolkit_commit=RECORDED_COMMIT,
                                   data=json.dumps({"pd_pct": 9.9123}), failed=True).handle,
        "failed_text": store.mint(source="analyst_worker_1", kind="result", produced_by=fit, toolkit_commit=RECORDED_COMMIT,
                                  data="fit diverged; last iterate PD = 9.9 %", failed=True).handle,
        "figure": store.mint(source="analyst_worker_0", kind="figure", produced_by="research_toolkit.xspec_utils.plot", toolkit_commit=RECORDED_COMMIT,
                             path=png, caption="PD versus energy", mime_type="image/png").handle,
        "paper": store.mint(source="lib", kind="paper", produced_by="read_paper", path=pdf, title="T",
                            source_path=pdf, source_sha256=sha256_file(pdf)).handle,
    }


def _workspace(world, report, probe: str | None = None) -> ReportWorkspace:
    """The lead's report workspace with its production scope: its own receipts plus what the workers'
    reports it judges cite (``agents.roles._receipt_scope``, as ``AnalystLeadAgent`` builds it)."""
    from auto_research.agents.roles import _receipt_scope

    cited = [f"{{{{{world[k]}}}}}" for k in ("logged", "printed", "returned", "unread", "failed_value", "failed_text",
                                              "figure", "paper")]
    worker = AnalystReport(summary="the worker's results", findings=cited, status="succeeded")
    ws = ReportWorkspace(report_path=world["tmp"] / "r.jsonl", report_model=AnalystReport, catalog={},
                         prose_fields=LEAD_REPORT_FIELDS, status_values=LEAD_STATUS_VALUES)
    ws.written_report = report
    ws.receipts = _receipt_scope(world["store"], "analyst_lead", [worker])
    ws.receipt_source = "analyst_lead"
    if probe is not None:  # the turn's what_to_probe brief, as write_report(report="what_to_probe") files it
        ws.briefs["what_to_probe"] = BriefReport(id="what_to_probe", value=ProbeBrief(what_to_probe=probe))
    return ws


def _chain(cycle: LeadCycle, ws: ReportWorkspace) -> list[str]:
    """The lead's ``turn_end`` chain as its definition names it: its own check, then the briefs'."""
    return [*lead_turn_problems(cycle, ws), *turn_brief_problems(ws)]


def _finding(text: str) -> AnalystReport:
    return AnalystReport(summary="The workers measured the polarization degree.", findings=[text],
                         status="succeeded")


def _triggers(world) -> dict[str, tuple[AnalystReport | None, dict, str]]:
    """clause -> (the report, the cycle's state (``probe``: the turn's what_to_probe brief), a phrase
    the refusal names)."""
    h = world
    missing = world["tmp"] / "deleted_plot.png"
    gone = FigureRef(path=missing, caption="PD versus energy, per DU", mime_type="image/png",
                     produced_by="research_toolkit.t.stub_tool", created_at=datetime.now().astimezone(),
                     sha256="0" * 64)
    rework = dict(summary="not settled", rework=True)
    return {
        "no_report": (None, {}, NO_REPORT),
        "missing_probe": (AnalystReport(**rework, rationale="the workers disagree"), {},
                          "no what_to_probe brief is written"),
        "missing_rationale": (AnalystReport(**rework), {"probe": "refit DU3"}, "rationale is empty"),
        "brief_handle": (AnalystReport(**rework, rationale="r"), {"probe": "refit {{analyst_worker_7:r4}}"},
                         "is not a receipt of this run"),
        "cap_spent": (AnalystReport(**rework, rationale="r"), {"probe": "refit DU3", "rounds_left": 0},
                      "No debate rounds remain"),
        "empty_summary": (AnalystReport(summary="  ", findings=["the fit converged"]), {}, EMPTY_SUMMARY),
        "no_findings": (AnalystReport(summary="all done", status="succeeded"), {}, "lists no findings"),
        "session_open": (AnalystReport(summary="s", findings=["f"]), {"session_open": True},
                         "coding session is still open"),
        "figure_missing": (AnalystReport(summary="s", findings=["f"], figures=[gone]), {}, "not a file"),
        "unresolved": (_finding("PD {{analyst_worker_7:r4}}."), {}, "not a receipt of this run"),
        "flagged_reference": (_finding(f"PD {{{{{h['failed_value']}#/pd_pct}}}} %."), {}, "cannot support a claim"),
        "flagged_quote": (_finding(f'PD {{{{{h["failed_text"]} "PD = 9.9 %"}}}}.'), {}, "cannot support a claim"),
        "unreadable_reference": (_finding(f"PD {{{{{h['returned']}#/pd_percent}}}} %."), {}, "cannot be read"),
        "attribution_without_locator": (_finding(f'PD {{{{{h["paper"]} "3.9 +/- 0.3 %"}}}}.'), {},
                                        "without saying where"),
        "locator_not_a_place": (_finding(f'The published {{{{{h["paper"]} "3.9 +/- 0.3 %" Table 2, and our PD '
                                         'is 4.02 per cent}}.'), {}, "holds more than a place"),
        "locator_on_result": (_finding(f'PD {{{{{h["returned"]} "pd_pct": 4.0213}}}} %.'), {},
                              "has text after its quote"),
        "bare_quote": (_finding(f'PD {{{{{h["printed"]} "4.0"}}}} %.'), {}, "is a bare number"),
        "quoted_copy": (_finding(f'PD {{{{{h["returned"]} "4.0213"}}}} %.'), {}, "restates values"),
        "quote_without_text": (_finding(f'PD rises with energy {{{{{h["figure"]} "PD rises with energy"}}}}.'), {},
                               "no text to quote"),
        "misquoted_span": (_finding(f'{{{{{h["printed"]} "PD = 4.2 +/- 0.2 %"}}}}.'), {}, "is not in"),
        "leftover_markup": (_finding(f"PD {{{{{h['returned']} / pd_pct}}}} %."), {},
                            "markup the check reads as nothing"),
        "reserved_delimiter": (_finding(f"PD ⟦{{{{{h['returned']}#/pd_pct}}}}⟧ %."), {}, "⟦ is drawn by the runtime"),
        "logged_quote": (_finding(f'PD {{{{{h["logged"]} "PD = 4.0 +/- 0.2 %"}}}}.'), {}, "quotes the log of fit_pol"),
        "no_store_end": (_finding(f'PD {{{{{h["unread"]} "PD = 5.1 +/- 0.4 %"}}}}.'), {},
                         "its chain reaches no store object"),
    }


HELPER_CLAUSES = tuple(c for clauses in EXTENDED.values() for c in clauses)


def test_every_refusable_clause_has_a_trigger(world):
    """Exhaustiveness, read from the configured jobs rather than a hand-kept list: a clause site added
    later, or a job the lead's class newly runs, fails here."""
    assert set(_turn_end_jobs("lead_report")) == LEAD_JOBS, "the lead's class runs another job: name its clauses"
    assert set(_turn_end_jobs("what_to_probe")) == PROBE_JOBS, "the probe brief runs another job: name its clauses"
    assert (len(LEAD_CLAUSES) + len(HELPER_CLAUSES) + len(BRIEF_CLAUSES) + len(LINEAGE_CLAUSES)
            + len(BINDING_CLAUSES)) == _refusable_clauses()
    assert set(_triggers(world)) == set(LEAD_CLAUSES) | set(BRIEF_CLAUSES) | set(LINEAGE_CLAUSES) | set(BINDING_CLAUSES)


@pytest.mark.parametrize("clause", [*LEAD_CLAUSES, "brief_handle", *LINEAGE_CLAUSES, *BINDING_CLAUSES])
def test_turn_end_refuses_the_clause_naming_its_problem(world, clause):
    report, state, needle = _triggers(world)[clause]
    cycle = LeadCycle(authoring_enabled=True, rounds_left=state.get("rounds_left", 2))
    cycle.session_open = state.get("session_open", False)
    problems = _chain(cycle, _workspace(world, report, state.get("probe")))
    assert any(needle in p for p in problems), f"{clause}: {needle!r} not in {problems}"


def test_each_report_shape_the_lead_files_is_accepted(world):
    """The refusals above are not the validator saying no to everything: a rework with its rationale
    and probe, a conclusion whose number is its own citation, and an honest failure each pass."""
    h = world
    accepted = [
        (AnalystReport(summary="not settled", rework=True, rationale="the workers disagree"), "refit DU3"),
        (_finding(f'Worker 1 measured {{{{{h["printed"]} "PD = 4.0 +/- 0.2 %"}}}}; the fit returned '
                  f"{{{{{h['returned']}#/pd_pct}}}} %."), None),
        (AnalystReport(summary="nothing could be measured", findings=["what blocked it"], status="failed"), None),
    ]
    for report, probe in accepted:
        assert _chain(LeadCycle(authoring_enabled=True, rounds_left=2),
                      _workspace(world, report, probe)) == [], report

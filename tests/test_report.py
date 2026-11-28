"""Publishing the reviewer's accepted report, the TeX log reader, and report_formats handling."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.briefs import filed
from auto_research.agents.react import TURN_END_TOOL, LeadCycleOutcome
from auto_research.graph import build_graph
from auto_research.provenance import ReceiptStore
from auto_research.report import cited_handles, publish_report, receipt_closure
from auto_research.report.writers import _errors_with_context
from auto_research.schemas import AnalystReport, ResearchRequest
from auto_research.schemas.literature import LiteratureReport
from auto_research.schemas.report import ResearchReport
from auto_research.schemas.review import ReviewerReport, ReviewerSection, ReviewerTable


@pytest.fixture
def store(tmp_path: Path) -> ReceiptStore:
    s = ReceiptStore(tmp_path / "receipts")
    raw = s.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.xspec_utils.fit", data="PD = 4.02 ± 0.21 %")
    s.mint(source="analyst_lead", kind="result", produced_by="research_toolkit.t.summarise", data="PD = 4.02", parents=[raw.handle])
    csv = tmp_path / "t.csv"
    csv.write_text("a,b\n1,2\n")
    s.mint(source="analyst_lead", kind="data", produced_by="research_toolkit.t.compare", path=csv)
    s.mint(source="lib", kind="paper", produced_by="read_paper", data="PD = 4.0 %", title="Paper")
    return s


def _report() -> ReviewerReport:
    return ReviewerReport(
        accepted=True,
        rationale="Agrees {{lib:p1}}.",
        assign_to="human",
        title="T",
        abstract='We find {{analyst_lead:r1 "PD = 4.02"}}.',
        sections=[ReviewerSection(heading="R", body="See {{analyst_lead:r1}}.")],
        key_findings=["Holds {{lib:p1}}."],
        tables=[ReviewerTable(caption="c", receipt="analyst_lead:d1")],
    )


def test_cited_handles_cover_prose_figures_and_table_receipts():
    assert cited_handles(_report(), own_source="rev") == ["lib:p1", "analyst_lead:r1", "analyst_lead:d1"]


def test_the_closure_carries_every_ancestor_once(store):
    handles = [r.handle for r in receipt_closure(store, ["analyst_lead:r1", "lib:p1"])]
    assert handles == ["analyst_lead:r1", "lib:p1", "analyst_worker_0:r1"]


def test_published_files_become_receipts_whose_parents_are_the_citations(store, tmp_path):
    tex = tmp_path / "report" / "report.tex"
    tex.parent.mkdir()
    tex.write_text("\\documentclass{article}")
    result = publish_report(
        _report(), store=store, run_id="r1", request_question="Q?", report_dir=tmp_path / "report",
        formats=["jsonl", "tex"], tex_path=tex,
    )
    assert set(result.artifacts) == {"tex", "jsonl"}
    tex_receipt = store.get(result.artifacts["tex"])
    assert tex_receipt.handle.startswith("rev:d") and tex_receipt.produced_by == "report_renderer"
    assert tex_receipt.parents == ["lib:p1", "analyst_lead:r1", "analyst_lead:d1"]
    machine = ResearchReport.model_validate_json(result.jsonl_path.read_text())
    assert machine.report == _report() and machine.artifacts == {"tex": result.artifacts["tex"]}
    assert machine.paper_attributions == []  # this report attributes no paper value
    assert {r.handle for r in machine.receipts} >= {"analyst_lead:r1", "analyst_worker_0:r1"}


def test_the_jsonl_lists_every_value_attributed_to_a_paper(store, tmp_path):
    report = _report().model_copy(update={"key_findings": ['The paper gives {{lib:p1 "PD = 4.0 %" Table 1}}.']})
    result = publish_report(report, store=store, run_id="r1", request_question="Q?",
                            report_dir=tmp_path / "report", formats=["jsonl"])
    [item] = result.research_report.paper_attributions
    assert (item.handle, item.value, item.locator) == ("lib:p1", "PD = 4.0 %", "Table 1")


def test_the_jsonl_is_written_only_when_configured(store, tmp_path):
    result = publish_report(
        _report(), store=store, run_id="r1", request_question="Q?", report_dir=tmp_path / "report",
        formats=["tex"],
    )
    assert result.jsonl_path is None and result.research_report is None
    assert not (tmp_path / "report" / "report.jsonl").exists()


def test_a_flag_on_a_cited_receipt_marks_the_published_report(store, tmp_path):
    store.mint(source="analyst_lead", kind="result", produced_by="research_toolkit.xspec_utils.fit", data="PD = 9.9", failed=True)
    report = _report().model_copy(update={"key_findings": ["Failed run {{analyst_lead:r2}}."]})
    result = publish_report(
        report, store=store, run_id="r1", request_question="Q?", report_dir=tmp_path / "report",
        formats=["jsonl"],
    )
    assert "failed" in store.get(result.artifacts["jsonl"]).flags


# -- the graph publishes what the reviewer filed ----------------------------------------------


class _Reviewer:
    def __init__(self, store):
        self.receipts = store

    async def review(self, request, *, arrived="request", report=None, **_):
        if arrived == "request":
            self.filed_briefs = filed("follow_up", "analyse")  # its follow_up brief (CLAUDE.md §9.8)
            return ReviewerReport(rationale="ok {{lib:p1}}", assign_to="analysts")
        return _report()


class _IO:
    last_receipts: dict = {}

    async def research(self, request, *, follow_up=None, key=None):
        return LiteratureReport(summary="s", status="succeeded")


class _Worker:
    async def analyze(self, task, *, peer_reports=(), key=None):
        return AnalystReport(summary="w", findings=["f"])


class _Lead:
    async def run_cycle(self, task, reports, *, sources=None, **kwargs):
        return LeadCycleOutcome(filed=TURN_END_TOOL, report=AnalystReport(summary="l", findings=["f"]))


def test_the_graph_publishes_the_accepted_report_as_jsonl(store, tmp_path, monkeypatch):
    monkeypatch.setattr("auto_research.graph.builder._report_dir", lambda run_id: tmp_path / "rep")
    graph = build_graph(
        reviewer=_Reviewer(store), io_agent=_IO(), workers=[_Worker()], lead=_Lead(),
        run_id="r1", receipts=store, report_formats=["jsonl"],
    )
    state = asyncio.run(graph.ainvoke({
        "request": ResearchRequest(question="Q?"), "report": None, "verdict": None,
        "arrived": "request", "human_rounds": 0,
        "lit_iterations": 0, "analysis_iterations": 0, "max_iterations": 2,
    }))
    assert state["verdict"] == _report()
    assert state["research_report"].report == _report()
    # Each report to the human has its own folder, so an earlier version keeps its bytes.
    assert state["report_jsonl"] == tmp_path / "rep" / "v1" / "report.jsonl"


# -- TeX log reading --------------------------------------------------------------------------

# An undefined macro is the one compile error a retry cannot fix from the `!` line alone:
# TeX names the macro only on the `l.<n>` context line. Observed live on Q21 2026-08-10,
# where two attempts failed identically on `\lesssim` and the run finished with no PDF.
_TEX_UNDEFINED_MACRO_LOG = r"""
This is pdfTeX, Version 3.14159265
! Undefined control sequence.
l.110 ...restrict the peak search to $|\tau| \lesssim
                                                     $ half the sub-observation
Some recovery noise here.
! Missing $ inserted.
<inserted text>
                $
l.204 \end{document}
!  ==> Fatal error occurred, no output PDF file produced!
"""


def test_compile_errors_carry_the_offending_source_line():
    """The error names *which* macro failed, not merely that something did."""
    errors = _errors_with_context(_TEX_UNDEFINED_MACRO_LOG)
    assert len(errors) == 3
    assert errors[0].startswith("! Undefined control sequence.")
    assert r"\lesssim" in errors[0] and "l.110" in errors[0]
    assert "l.204" in errors[1]


def test_compile_error_without_context_stays_bare():
    """TeX does not always print a context line; the bare message must not absorb a later one."""
    errors = _errors_with_context("! Emergency stop.\nno context here\nl.999 unrelated\n", lookahead=1)
    assert errors == ["! Emergency stop."]


def test_compile_error_context_does_not_leak_across_errors():
    errors = _errors_with_context("! First.\n! Second.\nl.7 belongs to second\n")
    assert errors[0] == "! First."
    assert "l.7" in errors[1]


# -- report_formats ---------------------------------------------------------------------------


def test_report_formats_empty_skips_report():
    from auto_research.graph.runtime import _normalize_report_formats

    assert _normalize_report_formats([], ["jsonl", "tex"]) == []


def test_report_formats_normalization():
    from auto_research.graph.runtime import _normalize_report_formats

    assert _normalize_report_formats(None, ["jsonl"]) == ["jsonl"]
    assert _normalize_report_formats("tex", ["jsonl"]) == ["tex"]
    assert _normalize_report_formats(["jsonl", "tex"], []) == ["jsonl", "tex"]
    with pytest.raises(ValueError, match="Unknown report_formats"):
        _normalize_report_formats(["pdf"], [])


def test_a_table_cites_in_one_cell_and_refuses_a_flagged_receipt(tmp_path):
    """Review 2026-11-03: a whole-receipt citation in a cell read as split; a failed result's table
    was typeset as computed values."""
    import json as _json

    from auto_research.provenance import ReceiptStore
    from auto_research.report.render import check_table
    from auto_research.schemas.review import ReviewerTable

    store = ReceiptStore(tmp_path / "receipts")
    good = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.t.fit",
                      data="E,PD\n2,4.0\n")
    bad = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.t.fit",
                     data="E,PD\n2,4.0\n", failed=True)
    cited = ReviewerTable(caption="Fit", columns=["band", "note"], rows=[["soft", f"see {{{{{good.handle}}}}}"]])
    assert check_table(cited, 1, store)[2] == []
    flagged = ReviewerTable(caption="Fit", receipt=bad.handle)
    assert any("marked failed" in p for p in check_table(flagged, 2, store)[2])


# -- value boxes (row 7): each value and quote in its box's macro --------------------------------


def test_each_value_and_quote_is_typeset_in_its_boxs_macro_after_xcolor(tmp_path):
    """Receipts minted through production (``guard_toolkit_call``): an evidence value and quote, a
    defaulted argument (fixed), a chosen one (its box, then the call), a paper value (its box, then
    its reference); a whole cite and a number written outside a citation stay unboxed. ``lualatex``
    is absent here: the source is checked; the compile is ``test_reviewer_report``'s skipped cell."""
    from tests.fixtures.reach import close_openers
    from tests.test_value_boxes import FIT_ROLES, RECORD, _fit, _Unit
    from auto_research.report.render import render_report

    try:
        unit = _Unit(tmp_path)
        unit.backend.returns["fit"] = FIT_ROLES
        unit.backend.answers["fit"] = lambda sent: {**_fit(sent), "stdout": "fit converged: chi2/dof = 1.8"}
        r1 = unit.call("fit", {"src": RECORD}).handle
        r2 = unit.call("fit", {"src": RECORD, "threshold": {"value": 2.0, "reason": "the brief's cut"}}).handle
    finally:
        close_openers()
    paper = unit.store.mint(source="lib", kind="paper", produced_by="read_paper", title="P",
                            data="We measure PD = 4.0 ± 0.2 % in the band.").handle
    forged = "\\arEvidence{9.99}"
    report = ReviewerReport(
        accepted=True, assign_to="human", rationale="r", title=f"Fit of {{{{{r1}#/fit/kT}}}}",
        abstract=(f"kT = {{{{{r1}#/fit/kT}}}}, printed {{{{{r1} \"chi2/dof = 1.8\"}}}}, default {{{{{r1}#/$args/threshold}}}}, "
                  f"chosen {{{{{r2}#/$args/threshold}}}}, paper {{{{{paper} \"PD = 4.0 ± 0.2 %\" Table 2}}}}; "
                  f"we ran 3 fits {forged} {{{{{r1}}}}}."),
        sections=[ReviewerSection(heading="Fit", body="Text.")], key_findings=["Found."])
    result = render_report(report, unit.store, tmp_path / "report", run_id="r1")
    assert result.problems == []
    tex = result.tex_path.read_text()
    head = tex[:tex.index("\\begin{document}")]
    assert head.index("\\usepackage{xcolor}") < head.index("{hyperref}")
    for name, rgb in (("arEvidence", "0A7D33"), ("arChoice", "0B57D0"), ("arFixed", "6B6B70"), ("arPaper", "9A5400")):
        assert f"\\definecolor{{{name}}}{{HTML}}{{{rgb}}}" in head
        letter = name[2]  # E, C, F, P: each box carries its letter, so it reads without colour (D1)
        assert (f"\\DeclareRobustCommand{{\\{name}}}[1]{{\\begingroup\\setlength{{\\fboxsep}}{{1pt}}"
                f"\\fcolorbox{{{name}}}{{{name}!12}}{{\\strut\\begingroup\\scriptsize\\sffamily {letter}\\endgroup\\,#1}}") in head
        # A quote is coloured text after its letter, never a box, so a long one breaks across lines (F2).
        assert (f"\\DeclareRobustCommand{{\\{name}Quote}}[1]{{\\textcolor{{{name}}}"
                f"{{\\begingroup\\scriptsize\\sffamily {letter}\\endgroup\\,#1}}}}") in head
    body = tex[tex.index("\\maketitle"):]
    legend = body[:body.index("\\begin{abstract}")]
    assert all(f"\\{m}{{{b}}}" in legend for m, b in (("arEvidence", "evidence"), ("arChoice", "choice"),
                                                       ("arFixed", "fixed"), ("arPaper", "paper")))
    assert "\\title{Fit of \\arEvidence{1.23}}" in tex
    assert "kT = \\arEvidence{1.23}, printed \\arEvidenceQuote{chi2/dof = 1.8}, default \\arFixed{1.00}~\\protect\\hyperlink" in tex
    assert "chosen \\arChoice{2.00}~\\protect\\hyperlink" in tex
    assert "paper \\arPaperQuote{PD = 4.0 ± 0.2 \\%}~\\protect\\hyperlink{ref-1}{[1]}" in tex
    # Written text draws no box: its backslash and braces are escaped; a plain number stays text.
    assert "we ran 3 fits \\textbackslash{}arEvidence\\{9.99\\} \\protect\\hyperlink" in tex


def test_a_quote_of_a_declared_log_is_refused_by_the_latex_view(tmp_path):
    """User ruling 1 (2026-11-28): the .tex is not written for a report quoting a declared log."""
    from tests.fixtures.reach import close_openers
    from tests.test_value_boxes import FIT_ROLES, RECORD, _fit, _Unit
    from auto_research.report.render import render_report

    try:
        unit = _Unit(tmp_path)
        unit.backend.returns["fit"], unit.backend.answers["fit"] = FIT_ROLES, _fit
        result = unit.call("fit", {"src": RECORD})
        (product,) = unit.products(result)
    finally:
        close_openers()
    report = ReviewerReport(accepted=True, assign_to="human", rationale="r", title="T",
                            abstract=f'The log says {{{{{product.handle} "chi2 = 3.21"}}}}.',
                            sections=[ReviewerSection(heading="S", body="Text.")], key_findings=["Found."])
    rendered = render_report(report, unit.store, tmp_path / "report", run_id="r1")
    assert rendered.tex_path is None and not (tmp_path / "report" / "report.tex").exists()
    assert rendered.problems and rendered.problems[0].startswith(f'{{{{{product.handle} "chi2 = 3.21"}}}} quotes the log of fit')

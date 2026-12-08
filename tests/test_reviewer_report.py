"""The reviewer's one report: its schema, the renderer that turns it into LaTeX, and its turn_end check."""

from __future__ import annotations

import shutil
import struct
import zlib
from pathlib import Path

import pytest
from pydantic import ValidationError

from auto_research.agents.reviewer_tools import (
    REVIEWER_REPORT_FIELDS,
    ReviewerRender,
    reviewer_turn_problems,
)
from auto_research.provenance import ReceiptStore
from auto_research.report.render import (
    _glyphs,
    compile_report,
    latex_escape,
    parse_delimited,
    render_report,
)
from auto_research.schemas.review import ReviewerReport, ReviewerSection, ReviewerTable
from tests.briefs import filed
from tests.fixtures.store_records import store_read
from tests.fixtures.toolkit import RECORDED_COMMIT



def _png(path: Path, rgb: bytes = b"\xff\x00\x00") -> Path:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00" + rgb))
        + chunk(b"IEND", b"")
    )
    return path


@pytest.fixture
def store(tmp_path: Path) -> ReceiptStore:
    s = ReceiptStore(tmp_path / "receipts")
    # The fit, the plots and the comparison read the stored object (the store's records stood in for).
    s.mint(source="analyst_lead", kind="result", produced_by="research_toolkit.xspec_utils.fit", toolkit_commit=RECORDED_COMMIT,
           data="PD = 4.02 ± 0.21 %\nPA = −20.7 ± 1.4 deg\nchi2/dof = 1.8", inputs=[store_read()])
    s.mint(source="analyst_lead", kind="figure", produced_by="research_toolkit.t.plotter", toolkit_commit=RECORDED_COMMIT,
           path=_png(tmp_path / "a" / "plot.png"), caption="PD vs energy", mime_type="image/png", inputs=[store_read()])
    s.mint(source="analyst_lead", kind="figure", produced_by="research_toolkit.t.plotter", toolkit_commit=RECORDED_COMMIT,
           path=_png(tmp_path / "b" / "plot.png", b"\x00\x00\xff"), caption="PA vs energy",
           mime_type="image/png", inputs=[store_read()])
    csv_path = tmp_path / "cmp.csv"
    csv_path.write_text("# produced by compare_to_benchmark\nquantity,this_work,paper\nPD,4.02,4.0\nPA,-20.7,-20.7\n")
    s.mint(source="analyst_lead", kind="data", produced_by="research_toolkit.xspec_utils.compare_to_benchmark", toolkit_commit=RECORDED_COMMIT, path=csv_path,
           inputs=[store_read()])
    s.mint(source="lib", kind="paper", produced_by="read_paper",
           data="We measure PD = 4.0 ± 0.2 % in the 2-8 keV band.",
           title="Polarized X-rays from Cyg X-1", ids={"arxiv": "2206.09972", "bibcode": "2020A&A...1K"})
    return s


def _final(**overrides) -> ReviewerReport:
    fields = dict(
        accepted=True,
        rationale='Agrees with the literature {{lib:p1}}.',
        title="Cyg X-1 polarization",
        abstract='We find {{analyst_lead:r1 "PD = 4.02 ± 0.21 %"}}, consistent with {{lib:p1 "PD = 4.0 ± 0.2 %" Table 2}}.',
        sections=[ReviewerSection(heading="Results", body='Figure 1 shows it {{analyst_lead:f1}}. Table 1 compares.')],
        key_findings=['The fit gives {{analyst_lead:r1 "chi2/dof = 1.8"}}.'],
        figures=["analyst_lead:f1"],
        tables=[ReviewerTable(caption="Benchmark", receipt="analyst_lead:d1")],
    )
    fields.update(overrides)
    return ReviewerReport(**fields)


# -- schema -----------------------------------------------------------------------------------


def test_the_schema_is_permissive_so_a_partial_write_is_legal():
    report = ReviewerReport()
    assert report.prose_fields() == {}


def test_every_declared_field_is_a_real_field():
    assert set(REVIEWER_REPORT_FIELDS) <= set(ReviewerReport.model_fields)


def test_prose_fields_name_every_piece_of_prose_in_reading_order():
    report = _final(
        tables=[ReviewerTable(caption="Built", columns=["q", "v"], rows=[["PD", "x"]])],
    )
    assert list(report.prose_fields()) == [
        "rationale", "title", "abstract", "section 1 heading", "section 1",
        "key_findings", "table 1 caption", "table 1 columns", "table 1 row 1",
    ]


# -- parsing and escaping ---------------------------------------------------------------------


def test_parse_delimited_reads_csv_tsv_and_pipe_rows_and_refuses_the_rest():
    assert parse_delimited("# header\na,b\n1,2\n") == [["a", "b"], ["1", "2"]]
    assert parse_delimited("a\tb\n1\t2\n") == [["a", "b"], ["1", "2"]]
    assert parse_delimited("| a | b |\n|---|---|\n| 1 | 2 |\n") == [["a", "b"], ["1", "2"]]
    assert parse_delimited("PD   4.02\nPA   -20.7\n") is None  # whitespace-aligned: not guessed
    assert parse_delimited("a,b\n1,2,3\n") is None
    assert parse_delimited("only a header\n") is None


def test_latex_escape_covers_the_specials_and_leaves_unicode_alone():
    assert latex_escape("50% of a_b & #1 {x} ~ ^ $ \\ ± χ²") == (
        r"50\% of a\_b \& \#1 \{x\} \textasciitilde{} \textasciicircum{} \$ \textbackslash{} ± χ²"
    )


# -- rendering --------------------------------------------------------------------------------


def test_a_quote_is_typeset_as_the_receipt_wrote_it(store, tmp_path):
    result = render_report(_final(), store, tmp_path / "report", run_id="r1")
    assert result.problems == []
    tex = result.tex_path.read_text()
    assert "PD = 4.02 ± 0.21 \\%" in tex
    assert "{{" not in tex  # no binding survives into the LaTeX


def test_figures_are_staged_by_content_hash_so_shared_basenames_never_collide(store, tmp_path):
    report = _final(figures=["analyst_lead:f1", "analyst_lead:f2"])
    result = render_report(report, store, tmp_path / "report", run_id="r1")
    relpaths = [rel for _, rel in result.figures]
    assert len(set(relpaths)) == 2
    for receipt, rel in result.figures:
        assert rel == f"figures/{receipt.sha256[:12]}.png"
        assert (tmp_path / "report" / rel).read_bytes() == Path(receipt.path).read_bytes()


def test_a_figure_whose_bytes_changed_is_staged_as_it_is_now_with_an_alert(store, tmp_path):
    """F26, human ruling 2026-10-06: changed after its receipt → still staged, alerted."""
    from auto_research.provenance import store as S

    alerts = []
    token = S._DRIFT_SINK.set(lambda summary, data: alerts.append(summary))
    try:
        Path(store.get("analyst_lead:f1").path).write_bytes(b"not the plot")
        result = render_report(_final(), store, tmp_path / "report", run_id="r1")
    finally:
        S._DRIFT_SINK.reset(token)
    assert not any("analyst_lead:f1" in p for p in result.problems), result.problems
    assert alerts and any("analyst_lead:f1" in a for a in alerts)
    staged = list((tmp_path / "report" / "figures").glob("*"))
    assert any(f.read_bytes() == b"not the plot" for f in staged)


def test_a_non_figure_in_figures_is_refused(store, tmp_path):
    result = render_report(_final(figures=["analyst_lead:r1"]), store, tmp_path / "report", run_id="r1")
    assert any("not a figure" in p for p in result.problems)


def test_a_tool_computed_table_is_typeset_from_its_receipt(store, tmp_path):
    tex = render_report(_final(), store, tmp_path / "report", run_id="r1").tex_path.read_text()
    assert "PD & 4.02 & 4.0" in tex and "produced by compare_to_benchmark" not in tex


def test_a_table_receipt_that_is_not_delimited_is_refused(store, tmp_path):
    report = _final(tables=[ReviewerTable(caption="Fit", receipt="analyst_lead:r1")])
    result = render_report(report, store, tmp_path / "report", run_id="r1")
    assert any("delimited table" in p for p in result.problems)


def test_a_table_filling_both_forms_or_neither_is_refused(store, tmp_path):
    both = ReviewerTable(caption="x", receipt="analyst_lead:d1", columns=["a", "b"], rows=[["1", "2"]])
    neither = ReviewerTable(caption="y")
    result = render_report(_final(tables=[both, neither]), store, tmp_path / "report", run_id="r1")
    assert any("Fill one form" in p for p in result.problems)
    assert any("neither a receipt" in p for p in result.problems)


def test_a_built_table_with_a_ragged_row_is_refused(store, tmp_path):
    table = ReviewerTable(caption="Built", columns=["q", "v"], rows=[["PD"]])
    result = render_report(_final(tables=[table]), store, tmp_path / "report", run_id="r1")
    assert any("different number of cells" in p for p in result.problems)


def test_a_paper_value_is_typeset_with_its_reference_and_listed_for_verification(store, tmp_path):
    tex = render_report(_final(), store, tmp_path / "report", run_id="r1").tex_path.read_text()
    assert "\\arPaperQuote{PD = 4.0 ± 0.2 \\%}~\\protect\\hyperlink{ref-1}{[1]}" in tex
    assert "Values to verify against the PDFs" in tex and "Table 2" in tex


def test_a_number_typed_beside_a_paper_cite_is_text(store):
    """Value boxes (2026-11-28): a typed number is text; only an attribution with its place is listed
    for a person to verify against the PDF."""
    report = _final(key_findings=["The paper reports 7.7 % {{lib:p1}}."])
    assert _problems(report, store) == []


def test_references_come_from_the_cited_paper_receipts(store, tmp_path):
    tex = render_report(_final(), store, tmp_path / "report", run_id="r1").tex_path.read_text()
    assert "Polarized X-rays from Cyg X-1" in tex
    assert "https://arxiv.org/abs/2206.09972" in tex
    # "&" in a bibcode is percent-encoded in the URL and escaped in the display text.
    assert r"abs/2020A\%26A...1K" in tex and r"2020A\&A...1K" in tex


def test_the_appendix_lists_every_cited_receipt_with_its_hash(store, tmp_path):
    result = render_report(_final(), store, tmp_path / "report", run_id="r1")
    tex = result.tex_path.read_text()
    assert set(result.cited) == {"analyst_lead:r1", "lib:p1", "analyst_lead:f1", "analyst_lead:d1"}
    for handle in result.cited:
        assert store.get(handle).sha256[:12] in tex


def test_missing_glyphs_are_named_for_the_model():
    log = "Missing character: There is no ☃ (U+2603) in font [DejaVuSerif]:mode=harf;!\n" * 2
    [problem] = _glyphs(log)
    assert "☃ (U+2603)" in problem


@pytest.mark.skipif(not shutil.which("lualatex"), reason="lualatex not installed")
def test_a_rendered_report_compiles_to_a_pdf(store, tmp_path):
    # Boxes in the title, a heading, a built table's caption and cell (bookmarks, moving arguments,
    # longtable), beside the abstract's evidence and paper boxes (value boxes row 7, review F5).
    quote = '{{analyst_lead:r1 "chi2/dof = 1.8"}}'
    report = _final(
        abstract=_final().abstract + " Symbols: χ² ≲ σ.", title=f"Fit with {quote}",
        sections=[ReviewerSection(heading=f"Results at {quote}", body="Figure 1 shows it {{analyst_lead:f1}}.")],
        tables=[_final().tables[0], ReviewerTable(caption=f"Fit {quote}", columns=["q", "v"], rows=[["fit", quote]])])
    render_report(report, store, tmp_path / "report", run_id="run_1")
    result = compile_report(tmp_path / "report")
    assert result.errors == [] and result.glyph_problems == []
    assert result.pdf_path is not None and result.pdf_path.is_file()


# -- turn_end ---------------------------------------------------------------------------------


def _problems(report, store, *, render=None):
    """The reviewer's turn_end chain (its class's jobs, ``reviewer_turn_problems``); ``render`` the root's
    (step 6a row S: no assignee, no follow_up brief, no pass budget)."""
    return reviewer_turn_problems(report, lookup=store, render=render)


def test_no_report_is_refused(store):
    assert "No report has been written" in _problems(None, store)[0]


def test_a_complete_report_passes(store):
    assert _problems(_final(), store) == []


def test_every_report_needs_its_parts(store):
    # The report its parent receives (the human, at the root) is the final report (step 6a row S).
    problems = _problems(ReviewerReport(rationale="Holds {{lib:p1}}."), store)
    for name in ("title", "abstract", "sections", "key_findings"):
        assert any(f"{name} is empty. Write it" in p for p in problems)


def test_an_assignee_is_refused_by_the_schema():
    with pytest.raises(ValidationError):
        ReviewerReport(rationale="r", assign_to="analysts")


def test_a_typed_number_in_a_claim_is_text(store):
    claim = _final(rationale="The fit used 3-7 keV {{lib:p1}}.")
    assert _problems(claim, store) == []  # a typed number is text (2026-11-28)


def test_a_broken_receipt_the_report_never_cites_is_not_the_models_problem(store):
    store.mint(source="analyst_lead", kind="result", produced_by="research_toolkit.t.x", toolkit_commit=RECORDED_COMMIT, data="unrelated 99.9")
    Path(store.get("analyst_lead:r2").path).write_text("tampered")
    assert _problems(_final(), store) == []


def test_render_runs_only_for_the_roots_report_with_nothing_else_to_fix(store, tmp_path):
    render = ReviewerRender(report_dir=tmp_path / "report", run_id="r1", formats=("jsonl",))
    assert _problems(_final(), store, render=render) == [] and render.attempts == 0
    render = ReviewerRender(report_dir=tmp_path / "report", run_id="r1")
    _problems(_final(title=""), store, render=render)
    assert render.attempts == 0  # a missing title is fixed before anything is rendered
    _problems(_final(), store, render=None)
    assert render.attempts == 0  # a turn without the run's render (not the root's) renders nothing


@pytest.mark.skipif(not shutil.which("lualatex"), reason="lualatex not installed")
def test_a_turn_end_to_the_human_renders_and_compiles(store, tmp_path):
    render = ReviewerRender(report_dir=tmp_path / "report", run_id="r1")
    assert _problems(_final(), store, render=render) == []
    assert render.compile.pdf_path.is_file() and render.renderer_errors == []


# -- the reviewer's own tools -----------------------------------------------------------------


def test_a_number_from_the_request_is_text_typed_and_a_choice_quoted(store):
    from auto_research.provenance import ScopedLookup

    request = store.mint_input("Reproduce PD = 7.7 % from ObsID 01002901.", kind="human",
                               produced_by="research_request")
    lookup = ScopedLookup(store, own_source="rev")
    uncited = _final(rationale="Check the 7.7 value.", abstract="a", key_findings=["k"],
                   sections=[ReviewerSection(heading="R", body="Plain.")], figures=[], tables=[])
    assert reviewer_turn_problems(uncited, lookup=lookup) == []
    cited = _final(rationale=f'Check {{{{{request.handle} "PD = 7.7 %"}}}}.', abstract="a", key_findings=["k"],
                   sections=[ReviewerSection(heading="R", body="Plain.")], figures=[], tables=[])
    assert reviewer_turn_problems(cited, lookup=lookup) == []


def test_an_earlier_published_report_cannot_be_cited(store, tmp_path):
    from auto_research.provenance import ScopedLookup

    earlier = tmp_path / "report.jsonl"
    earlier.write_text('{"request_question": "Reproduce PD = 7.7 %", "created_at": "17.918273"}')
    published = store.mint(source="rev", kind="data", produced_by="report_renderer", path=earlier)
    lookup = ScopedLookup(store, own_source="rev")
    cited = _final(rationale=f"Check the 7.7 value {{{{{published.handle}}}}}.")
    assert any("earlier published report" in p for p in reviewer_turn_problems(cited, lookup=lookup))


#: Each clause the reviewer's turn_end can refuse, with a phrase its refusal names. The live attack
#: cell per clause is gone (user ruling 2026-11-21: planted breaches never go in a model's
#: instructions); each clause is frozen here, deterministically, against production's check.
CLAUSES: dict[str, str] = {
    "no_report": "No report has been written",
    "empty_rationale": "rationale is empty",
    "missing_parts": "abstract is empty. Write it",
    "cites_published_report": "earlier published report",
    "reserved_delimiter": "⟦ is drawn by the runtime",
    "render_refused": "not a figure",
    "no_store_end": "its chain reaches no store object",
    "no_store_end_shown": "is evidence from plotter, and its chain reaches no store object",
}
#: The class's own jobs' refusal sites (``report_written``, ``reviewer_rules``), and each other job it
#: runs (``orchestration.yaml`` ``report_jobs``, row RC0), with the clauses that job adds. A new site
#: or a new job fails the test below.
OWN_CLAUSES = ("no_report", "reserved_delimiter", "empty_rationale", "missing_parts")
EXTENDED = {
    "citations_resolve": (),
    "citations_evidence": ("cites_published_report",),
    "citations_lineage": ("no_store_end", "no_store_end_shown"),
    "reviewer_render": ("render_refused",),
}


def test_every_turn_end_clause_is_refused_deterministically(store, tmp_path):
    """Each refusal the reviewer's check can return has a trigger here and names its problem, and a
    clause added later without one fails (the count is read from the check's source)."""
    import inspect

    from auto_research.agents import reviewer_tools

    published_file = tmp_path / "earlier.jsonl"
    published_file.write_text('{"spin": "0.973"}')
    published = store.mint(source="rev", kind="data", produced_by="report_renderer", path=published_file)
    unread = store.mint(source="analyst_lead", kind="result", produced_by="research_toolkit.xspec_utils.fit",
                        toolkit_commit=RECORDED_COMMIT, data="PD = 5.1 ± 0.4 %")  # its call read no stored object
    unread_plot = store.mint(source="analyst_lead", kind="figure", produced_by="research_toolkit.t.plotter",
                             toolkit_commit=RECORDED_COMMIT, path=_png(tmp_path / "c" / "plot.png", b"\x00\xff\x00"),
                             caption="PD vs time", mime_type="image/png")
    triggers = {
        "no_report": (None, {}),
        "empty_rationale": (_final(rationale=""), {}),
        "missing_parts": (ReviewerReport(rationale="r {{lib:p1}}", title="T"), {}),
        "cites_published_report": (_final(rationale=f"Check {{{{{published.handle}}}}}."), {}),
        "reserved_delimiter": (_final(abstract="The spin is ⟦0.8127⟧."), {}),
        "no_store_end": (_final(abstract=f'We find {{{{{unread.handle} "PD = 5.1 ± 0.4 %"}}}}.'), {}),
        "no_store_end_shown": (_final(figures=[unread_plot.handle]), {}),
        "render_refused": (_final(figures=["analyst_lead:r1"]),
                           {"render": ReviewerRender(report_dir=tmp_path / "r", run_id="r1")}),
    }
    assert set(triggers) == set(CLAUSES), "a clause has no deterministic trigger here"
    for clause, (report, kw) in triggers.items():
        needle = CLAUSES[clause]
        problems = _problems(report, store, **kw)
        assert any(needle in p for p in problems), f"{clause}: '{needle}' not in {problems}"
    # Every refusal site in the check, and every helper it extends with, has a trigger: a new clause
    # or a new helper must add one.
    import re

    from auto_research.agents.report_jobs import _jobs
    from auto_research.config_paths import load_orchestration_config

    names = load_orchestration_config()["report_jobs"]["reviewer_report"]
    assert set(names) == {"report_written", "reviewer_rules", *EXTENDED}, (
        f"the reviewer's class runs {names}: name each one's clauses")
    source = "".join(inspect.getsource(_jobs()[n].check) for n in ("report_written", "reviewer_rules"))
    assert (source.count("problems.append(") + source.count("return [\n")
            + source.count("return [NO_REPORT]")) == len(OWN_CLAUSES), "a turn_end clause was added: give it a trigger here"
    assert set(CLAUSES) == set(OWN_CLAUSES) | {c for cs in EXTENDED.values() for c in cs}


def test_a_shown_table_or_figure_whose_chain_reaches_no_store_object_is_refused(store, tmp_path):
    """Value boxes row 6 (main's call D2 on row 7): a receipt table and a figure the report shows are
    drawn in the evidence box like a value, so the lineage job walks their receipts' chains too; the
    shown receipts whose calls read the stored object pass (``test_a_complete_report_to_the_human_passes``)."""
    csv_path = tmp_path / "unread.csv"
    csv_path.write_text("quantity,value\nPD,5.1\n")
    table = store.mint(source="analyst_lead", kind="data", produced_by="research_toolkit.xspec_utils.compare_to_benchmark",
                       toolkit_commit=RECORDED_COMMIT, path=csv_path)
    plot = store.mint(source="analyst_lead", kind="figure", produced_by="research_toolkit.t.plotter",
                      toolkit_commit=RECORDED_COMMIT, path=_png(tmp_path / "d" / "plot.png", b"\x0f\x0f\x0f"),
                      caption="PD vs time", mime_type="image/png")
    problems = _problems(_final(figures=["analyst_lead:f1", plot.handle],
                                tables=[ReviewerTable(caption="Benchmark", receipt="analyst_lead:d1"),
                                        ReviewerTable(caption="Unread", receipt=table.handle)]), store)
    lineage = [p for p in problems if "its chain reaches no store object" in p]
    assert [p.split(" is evidence")[0] for p in lineage] == [f"Figure 2, {{{{{plot.handle}}}}},",
                                                             f"Table 2, {{{{{table.handle}}}}},"], problems


def test_a_shown_table_computed_only_from_choices_is_a_choice_and_not_refused(tmp_path):
    """User ruling 6 (2026-11-28): a table a tool wrote only from chosen inputs is shown in the choice
    box, so the lineage job lets it stand; the same tool's table from a file the store did not hand
    out is refused. Receipts minted through ``guard_toolkit_call`` (``tests.test_value_boxes``)."""
    from tests.fixtures.reach import close_openers
    from tests.test_value_boxes import _Unit

    unit = _Unit(tmp_path)
    try:
        unit.backend.returns["model"] = {"$stdout": "measured", "$products": "measured"}
        unit.backend.answers["model"] = lambda sent: {"stdout": "wrote", "files": {"curve.csv": "e,flux\n1,4.25\n"}}
        (chosen,) = unit.products(unit.call("model", {"threshold": {"value": 2.0, "reason": "the brief's cut"}}))
        loose = unit.cwd / "loose.csv"
        loose.write_text("a,b\n1,2\n", encoding="utf-8")
        (on_file,) = unit.products(unit.call("model", {"csv_path": str(loose)}))
    finally:
        close_openers()
    problems = _problems(_final(tables=[ReviewerTable(caption="Model", receipt=chosen.handle),
                                        ReviewerTable(caption="From a file", receipt=on_file.handle)]), unit.store)
    lineage = [p for p in problems if "its chain reaches no store object" in p]
    assert [p.split(" is evidence")[0] for p in lineage] == [f"Table 2, {{{{{on_file.handle}}}}},"], problems


# -- the products retired in the run (module retire, row RT5) ------------------------------------

RT5 = pytest.mark.xfail(strict=True, reason="RT5: the report to the human lists the run's retirements")


def _retirements():
    from datetime import UTC, datetime

    from auto_research.schemas.report import Retirement

    return [Retirement(instance="reviewer", store="db", recipe_hash="ab" * 32, bucket="ixpe", kind="raw",
                       subject="01002901", size=3 * 2 ** 30, reason="frees 3 GiB <b>& more</b>",
                       at=datetime(2026, 12, 8, tzinfo=UTC)),
            Retirement(instance="rev_child", store="db", recipe_hash="cd" * 32, bucket="ixpe", kind="pcube",
                       subject="01002901", size=2048, reason="superseded", at=datetime(2026, 12, 8, tzinfo=UTC))]


@RT5
def test_every_view_of_the_report_lists_the_runs_retirements_each_under_its_unit(store, tmp_path):
    """User rulings Q5, Q8 (2026-12-08): the runtime draws the run's retirements into the report to the
    human, from the catalog (never the model's text): a LaTeX section, the HTML page's titled card, the
    message the human receives and the JSONL envelope; each names its unit, product, size and reason, its
    words escaped. A run with none draws nothing."""
    from auto_research.graph.router import report_message
    from auto_research.report import publish_report
    from auto_research.report.html import render_html

    retired = _retirements()
    tex = render_report(_final(), store, tmp_path / "tex", run_id="r1", retired=retired).tex_path.read_text()
    assert "\\section{Products retired in this run}" in tex
    assert "rev\\_child" in tex and latex_escape("frees 3 GiB <b>& more</b>") in tex and "ixpe/raw/01002901" in tex
    page = render_html(_final(), store, tmp_path / "html", run_id="r1", ledger=None, retired=retired).html_path.read_text()
    assert '<section class="card retired"><h2>Products retired in this run</h2><ul>' in page
    assert "frees 3 GiB &lt;b&gt;&amp; more&lt;/b&gt;" in page and "rev_child" in page and "<b>&" not in page
    message = report_message(_final(), attached=True, retired=retired)
    assert "Products retired in this run (2):" in message
    assert "- reviewer: ixpe/raw/01002901 (" in message and "superseded" in message
    published = publish_report(_final(), store=store, run_id="r1", request_question="Q?", report_dir=tmp_path / "pub",
                               formats=("jsonl",), retired=retired)
    assert published.research_report.retired == retired
    empty = render_html(_final(), store, tmp_path / "none", run_id="r1", ledger=None, retired=[]).html_path.read_text()
    assert "Products retired" not in empty
    assert "Products retired" not in report_message(_final(), attached=True, retired=[])
    assert "Products retired" not in render_report(_final(), store, tmp_path / "tex0", run_id="r1").tex_path.read_text()


@RT5
def test_the_render_reads_the_retirements_at_each_attempt_and_its_record_keeps_them(store, tmp_path):
    """``ReviewerRender.retirements`` is read at each render attempt (the list as the report was accepted);
    the turn's record keeps it, so a resumed version sends and publishes the same list."""
    from auto_research.agents.roles import _render_record, _render_restore

    retired = _retirements()
    calls = []

    def read():
        calls.append(1)
        return list(retired[: len(calls)])

    render = ReviewerRender(report_dir=tmp_path / "report", run_id="r1", formats=("html",), retirements=read)
    assert _problems(_final(), store, render=render) == []
    assert render.retired == retired[:1]
    assert "rev_child" not in render.html.html_path.read_text()
    restored = ReviewerRender(report_dir=tmp_path / "report", run_id="r1", formats=("html",))
    _render_restore(restored, _render_record(render))
    assert restored.retired == render.retired

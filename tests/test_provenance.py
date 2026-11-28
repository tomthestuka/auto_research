"""Receipts and the scoped-grounding check (provenance P0)."""

import json

import pytest

from auto_research.provenance import (
    ReceiptStore,
    bounded_find,
    check_bindings,
    check_report_fields,
    normalise,
    render_bindings,
)
from auto_research.schemas.artifacts import Receipt
from tests.fixtures.toolkit import RECORDED_COMMIT


@pytest.fixture
def openers():
    """``tests.fixtures.reach.opener_for``: a real opener per set of roots, closed after the test."""
    from tests.fixtures.reach import close_openers, opener_for

    yield opener_for
    close_openers()


@pytest.fixture
def store(tmp_path):
    return ReceiptStore(tmp_path / "receipts")


def _result(store, text, source="analyst_worker_0", **kw):
    return store.mint(source=source, kind="result", produced_by="research_toolkit.xspec_utils.fit", data=text,
                      **{"toolkit_commit": RECORDED_COMMIT, **kw})


# -- store ------------------------------------------------------------------------------------

def test_handles_count_per_source_and_kind(store, tmp_path):
    a = _result(store, "one")
    b = _result(store, "two")
    png = tmp_path / "p.png"
    png.write_bytes(b"\x89PNG")
    f = store.mint(source="analyst_worker_0", kind="figure", produced_by="research_toolkit.t.plot", toolkit_commit=RECORDED_COMMIT, path=png,
                   caption="c", mime_type="image/png")
    other = _result(store, "three", source="lib")
    assert [a.handle, b.handle, f.handle, other.handle] == [
        "analyst_worker_0:r1", "analyst_worker_0:r2", "analyst_worker_0:f1", "lib:r1"]


def test_store_replays_its_ledger_so_handles_survive_a_resume(store):
    _result(store, "one")
    again = ReceiptStore(store.root)
    assert again.get("analyst_worker_0:r1") is not None
    assert _result(again, "two").handle == "analyst_worker_0:r2"


def test_sha_is_runtime_computed_and_verify_catches_tampering(store, tmp_path):
    data = tmp_path / "t.csv"
    data.write_text("a,b\n1,2\n")
    r = store.mint(source="w", kind="data", produced_by="research_toolkit.t.tool", toolkit_commit=RECORDED_COMMIT, path=data)
    assert store.verify(r.handle) is None
    data.write_text("a,b\n1,3\n")
    assert "no longer match" in store.verify(r.handle)
    data.unlink()
    assert "not a file" in store.verify(r.handle)


def test_input_hash_links_parent_and_flags_propagate(store, tmp_path):
    produced = tmp_path / "prod.csv"
    produced.write_text("x\n")
    parent = store.mint(source="w", kind="data", produced_by="research_toolkit.t.reduce", toolkit_commit=RECORDED_COMMIT, path=produced, failed=True)
    child = _result(store, "derived", inputs=[store.hash_input(produced)])
    assert child.parents == [parent.handle]
    assert child.flags == ["failed"]
    assert [r.handle for r in store.ancestors(child.handle)] == [parent.handle]


def test_a_flag_the_caller_found_marks_the_receipt_and_its_descendants(store, tmp_path):
    """Synthetic data is a store bucket the config declares synthetic (``store.records``), never a
    folder name: a file named like the retired ``synth…`` marker flags nothing."""
    named = tmp_path / "synth260924-abc123" / "evt.fits"
    named.parent.mkdir(parents=True)
    named.write_bytes(b"x")
    assert _result(store, "PD = 1.0", inputs=[store.hash_input(named)]).flags == []
    marked = _result(store, "PD = 1.0", flags=["synthetic"])
    assert marked.flags == ["synthetic"]
    assert _result(store, "child", parents=[marked.handle]).flags == ["synthetic"]


def test_directory_inputs_hash_by_listing(store, tmp_path):
    d = tmp_path / "obs"
    d.mkdir()
    (d / "a").write_text("1")
    entry = store.hash_input(d)
    assert entry.basis == "listing"


def test_receipt_rejects_a_handle_naming_another_kind(tmp_path):
    with pytest.raises(ValueError):
        Receipt(handle="w:f1", kind="result", path=tmp_path, sha256="0" * 64, produced_by="research_toolkit.t.t",
                created_at="2026-09-24T00:00:00Z")


# -- boundaries -------------------------------------------------------------------------------

@pytest.mark.parametrize("hay,needle,ok", [
    ("PD = -0.51 %", "0.51", False),      # sign flip
    ("PD = 10.51 %", "0.51", False),      # digit glued before
    ("PD = 0.5123", "0.51", False),       # digit glued after
    ("x = 1.2e-3", "1.2", False),         # exponent follows
    ("range 10-20 keV", "-20", False),    # range dash is not a minus
    ("PD = 4.0.", "4.0", True),           # sentence full stop
    ("3.453 +/-0.194", "0.194", True),    # "+/-" is an error bar
    ("PA = -20.67", "-20.67", True),
])
def test_bounded_find(hay, needle, ok):
    assert bounded_find(normalise(hay, "result"), normalise(needle, "result")) is ok


def test_nfc_not_nfkc_superscripts_stay_distinct():
    assert not bounded_find(normalise("flux 10²³", "result"), "1023")


def test_paper_normalisation_rejoins_spaced_number_tokens():
    hay = normalise("PD of 4 . 0 ± 0 . 2 % and PA - 20 . ◦ 7", "paper")
    assert bounded_find(hay, normalise("4.0 ± 0.2 %", "paper"))
    assert not bounded_find(normalise("counts 4 02", "paper"), "402")


# -- scoped grounding -------------------------------------------------------------------------

def test_a_number_is_grounded_by_its_own_citation_never_by_one_beside_it(store):
    """User ruling 2026-11-03: one citing syntax; a citation grounds no neighbouring typed number."""
    r = _result(store, "PD=3.453 +/- 0.194 %, PA=-20.67 +/- 1.61 deg")
    ok = check_bindings(f'PD is {{{{{r.handle} "PD=3.453 +/- 0.194 %"}}}}.', store)
    assert ok.problems == []
    bad = check_bindings(f"PD is 3.453 % {{{{{r.handle}}}}}.", store)
    assert len(bad.problems) == 1 and '"3.453"' in bad.problems[0]
    assert f'{{{{{r.handle} "3.453"}}}}' in bad.problems[0]  # the quote that binds it


def test_unicode_minus_in_a_quote_matches_ascii_output(store):
    r = _result(store, "PA=-20.67")
    assert check_bindings(f'PA {{{{{r.handle} "PA=−20.67"}}}}', store).problems == []


def test_sign_flip_in_prose_is_rejected(store):
    r = _result(store, "PA=-20.67")
    assert check_bindings(f"PA = 20.67° {{{{{r.handle}}}}}", store).problems


def test_no_citation_means_nothing_grounds(store):
    _result(store, "PD=3.453")
    res = check_bindings("PD is 3.453 %.", store)
    assert "types numbers outside a citation" in res.problems[0]


def test_pinned_quote_must_be_exact(store):
    r = _result(store, "PD = 4.02 +/- 0.21 %")
    assert check_bindings(f'{{{{{r.handle} "PD = 4.02 +/- 0.21 %"}}}}', store).problems == []
    assert check_bindings(f'{{{{{r.handle} "PD = 4.2 +/- 0.21 %"}}}}', store).problems


def test_flagged_receipt_grounds_nothing(store):
    r = _result(store, "PD=3.4", failed=True)
    assert check_bindings(f"PD 3.4 {{{{{r.handle}}}}}", store).problems
    assert "marked failed" in check_bindings(f'{{{{{r.handle} "PD=3.4"}}}}', store).problems[0]


def test_unknown_handle_and_self_alias(store):
    assert "not a receipt" in check_bindings("see {{w:r9}}", store).problems[0]
    r = _result(store, "N=12", source="analyst_worker_0")
    assert check_bindings('{{self:r1 "N=12"}}', store, own_source="analyst_worker_0").problems == []
    assert r.handle == "analyst_worker_0:r1"


def test_exemptions_figures_years_and_source_names(store):
    res = check_bindings("Figure 3 and Figs. 2–5 show GRS 1915+105 (Krawczynski et al. 2022).", store)
    assert res.problems == []


def test_source_designations_pass_with_any_sign_and_ranges_stay_refused(store):
    """En dash (U+2013) designations are exempt like hyphen and U+2212 ones; an en-dash range is not."""
    for name in ("Swift J1727.8–1613", "4U 1630–47", "GX 339–4", "4U 1630-47", "4U 1630−47", "GX 339-4"):
        assert check_bindings(f"We observed {name}.", store).problems == [], name
    for prose in ("The 2–8 keV band.", "PD 2–8 was used.", "between 3–5 sources"):
        assert check_bindings(prose, store).problems, prose


def test_exempt_spans_from_a_markup_caller(store):
    prose = "$\\chi^2$ is small"
    assert check_bindings(prose, store).problems
    i = prose.index("2")
    assert check_bindings(prose, store, exempt_spans=[(i, i + 1)]).problems == []


def test_findings_are_scoped_per_item_and_summary_by_the_whole_report(store):
    a = _result(store, "PD=3.453")
    b = _result(store, "PA=-20.67")
    res = check_report_fields({
        "summary": f'PD {{{{{a.handle} "PD=3.453"}}}} and PA {{{{{b.handle} "PA=-20.67"}}}}.',
        "findings": [f'{{{{{a.handle} "PD=3.453"}}}}', f'{{{{{a.handle} "PA=-20.67"}}}}', f'{{{{{b.handle} "PA=-20.67"}}}}'],
    }, store)
    assert len(res.problems) == 1 and res.problems[0].startswith("finding 2")  # quoted from the wrong one


def test_render_replaces_quotes_and_cites(store):
    r = _result(store, "PD = 4.02 %")
    prose = f'We find {{{{{r.handle} "PD = 4.02 %"}}}} {{{{{r.handle}}}}}.'
    out = render_bindings(prose, quote=lambda q: q.replace("%", r"\%"), cite=lambda h: "")
    assert out == r"We find PD = 4.02 \% ."


def test_a_broken_scope_receipt_grounds_nothing_and_raises_nothing(store, tmp_path):
    data = tmp_path / "gone.csv"
    data.write_text("PD 9.9\n")
    stale = store.mint(source="w", kind="data", produced_by="research_toolkit.t.t", toolkit_commit=RECORDED_COMMIT, path=data)
    data.unlink()
    good = _result(store, "PD=3.453")
    res = check_report_fields({"summary": "PD 3.453."}, store, itemised=(),
                              scope=[stale.handle, good.handle])
    # The typed number is refused (no citation binds it); the stale scope receipt raises nothing
    # and the hint names only the good one.
    assert len(res.problems) == 1 and f'{{{{{good.handle} "3.453"}}}}' in res.problems[0]
    assert stale.handle not in res.problems[0]


def test_normalised_texts_are_computed_once_per_report(store):
    r = _result(store, "PD=3.453")
    calls = []

    class Counting:
        def get(self, h):
            return store.get(h)

        def verify(self, h):
            calls.append(h)
            return store.verify(h)

        def text(self, h):
            return store.text(h)

    check_report_fields({"summary": f"PD 3.453 {{{{{r.handle}}}}}",
                         "findings": [f"PD 3.453 {{{{{r.handle}}}}}"] * 5}, Counting())
    assert calls == [r.handle]


def test_source_names_with_a_hyphenated_number_are_not_numbers(store):
    assert check_bindings("Cyg X-1, Sco X-1 and DU-3 were observed.", store).problems == []


def test_a_range_grounds_against_the_same_range(store):
    r = _result(store, "fit in the 2-8 keV band; also 1.2e-3")
    assert check_bindings(f'Fit the {{{{{r.handle} "2-8 keV"}}}} band.', store).problems == []
    assert check_bindings(f"The value 3 {{{{{r.handle}}}}}.", store).problems  # exponent is not "3"


def test_edit_report_serves_a_report_that_is_not_figured(tmp_path, store):
    import asyncio

    from pydantic import Field

    from auto_research.agents.react import (
        ReportWorkspace, edit_report_tool_def, execute_edit_report, execute_write_report,
    )
    from auto_research.schemas.base import MessageModel

    class Plain(MessageModel):
        abstract: str = Field(description="What the review concluded.")
        rationale: str | None = Field(default=None, description="Why, in the reviewer's words.")

    spec = edit_report_tool_def(("abstract", "rationale"), (), Plain, "Write your review.")
    # A7: Edit over the draft document; the role's own text follows the layout's edit text.
    assert set(spec["input_schema"]["properties"]) == {"old_string", "new_string", "replace_all"}
    assert "Write your review." in spec["description"] and "# abstract —" in spec["description"]
    assert "# figures" not in spec["description"]

    r = _result(store, "PD=3.453")
    ws = ReportWorkspace(report_path=tmp_path / "rev.jsonl", report_model=Plain, catalog={},
                         prose_fields=("abstract", "rationale"), receipts=store,
                         provenance_check=lambda rep: check_bindings(rep.abstract, store))
    out = asyncio.run(execute_write_report(ws, {"content": f'# abstract\nPD {{{{{r.handle} "PD=3.453"}}}}\n'}))
    assert not out.is_error and "Provenance" not in out.text
    out = asyncio.run(execute_edit_report(ws, {"old_string": f'PD {{{{{r.handle} "PD=3.453"}}}}', "new_string": "PD 3.45"}))
    assert "turn_end will refuse until these are fixed:\nresult · evidence:" in out.text


def test_inputs_are_citable_by_every_unit_but_ground_only_when_cited(store):
    from auto_research.provenance import ScopedLookup

    ask = store.mint_input("Is PD stable across 2-8 keV in ObsID 02008401?", kind="human",
                           produced_by="research_request")
    assert store.mint_input("Is PD stable across 2-8 keV in ObsID 02008401?", kind="human",
                            produced_by="research_request").handle == ask.handle
    view = ScopedLookup(store, own_source="analyst_worker_0")
    assert ask.handle in view.handles()
    # Visible is not in scope: a number the task stated is repeatable only with the task cited.
    assert check_bindings("We analysed ObsID 02008401.", view).problems
    assert check_bindings(f"We analysed ObsID 02008401 {{{{{ask.handle}}}}}.", view).problems  # beside it: no
    assert check_bindings(f'We analysed ObsID {{{{{ask.handle} "02008401"}}}}.', view).problems == []


def test_math_alphanumerics_fold_but_superscripts_do_not():
    assert normalise("𝜎 = 𝟑.𝟐", "paper") == normalise("σ = 3.2", "paper")
    assert not bounded_find(normalise("flux 10²³", "paper"), "1023")


def test_a_failed_quote_names_the_closest_passage(store):
    r = _result(store, "The fit gives PD = 4.01 ± 0.20 % in the 2-8 keV band.")
    res = check_bindings(f'{{{{{r.handle} "PD = 4.1 ± 0.20 %"}}}}', store)
    assert "closest passage" in res.problems[0] and "PD = 4.01 ± 0.20 %" in res.problems[0]


def test_a_changed_original_file_fails_verify(store, tmp_path):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.7 original")
    from auto_research.provenance import sha256_file

    r = store.mint(source="lib", kind="paper", produced_by="read_paper", data="PD = 4.0",
                   title="T", source_sha256=sha256_file(pdf), source_path=pdf)
    assert store.verify(r.handle) is None
    pdf.write_bytes(b"%PDF-1.7 altered")
    assert "has changed" in store.verify(r.handle)


def test_ordinals_that_name_roles_and_steps_are_not_numbers(store):
    text = "Worker 0 and worker 1 agree; DU 2 in round 3 at step 4 of link 1."
    assert check_bindings(text, store).problems == []


def test_the_closest_passage_is_itself_quotable(store):
    import re as _re

    text = ("The PA is -20.7 ◦ ± 1.4 ◦ in the soft state, and -20 ◦.7 ± 1◦.4 in the hard state, respec-\n"
            "tively, with PD = 4.01 ± 0.20% overall.")
    r = store.mint(source="lib", kind="result", produced_by="research_toolkit.t.extract", toolkit_commit=RECORDED_COMMIT, data=text, title="T")
    for bad in ('-20.7 ± 1.4 in the hard state, respectively', 'PD = 4.1 ± 0.20%', 'soft state, and -21'):
        res = check_bindings(f'{{{{{r.handle} "{bad}"}}}}', store)
        hint = _re.search(r'closest passage in \S+ reads: "(.*)"\.', res.problems[0])
        if hint:
            again = check_bindings(f'{{{{{r.handle} "{hint.group(1)}"}}}}', store)
            assert again.problems == [], (bad, hint.group(1), again.problems)


def test_a_line_broken_word_matches_in_raw_and_collapsed_form():
    # Page/PDF text normalisation, kept at the function level: since 2026-09-25 no web or paper
    # text grounds a number (``is_evidence``), so the check itself never reaches this path.
    from auto_research.provenance.bindings import bounded_find, normalise

    hay = normalise("in the hard state, respec-\ntively, with PD", "web")
    for q in ("hard state, respec- tively, with", "hard state, respectively, with"):
        assert bounded_find(hay, normalise(q, "web")), q


def test_a_signed_value_in_a_table_row_is_not_read_as_a_range(store):
    from auto_research.provenance.bindings import bounded_find, normalise

    r = store.mint(source="lib", kind="result", produced_by="research_toolkit.t.extract", toolkit_commit=RECORDED_COMMIT,
                   data="Cyg X-1 4.1 ± 0.2 −22 ± 2 [31]\nband 2 - 8 keV")
    assert check_bindings(f'{{{{{r.handle} "−22 ± 2"}}}}', store).problems == []
    assert check_bindings(f"PA = −22 ± 2 {{{{{r.handle}}}}}", store).problems  # typed beside a citation
    hay = normalise("band 2 - 8 keV", "web")  # page text spaces a range; normalised both ways
    for q in ("2 - 8 keV", "2-8 keV"):
        assert bounded_find(hay, normalise(q, "web")), q


def test_enumerators_identifiers_and_status_codes_are_not_numbers(store):
    text = ("Found via search: (1) the first paper, (2) arXiv:2101.00001v2 and astro-ph/0601001, "
            "doi 10.3847/1538-4357/ac1234, bibcode 2022Sci...378..650K; arxiv returned "
            '"401 Unauthorized" and nasa_ads HTTP 429.')
    assert check_bindings(text, store).problems == []
    # a bare 4.5-digit value is still a number
    assert check_bindings("the flux is 3456.12345 counts", store).problems


def test_quote_hint_names_the_receipt_that_holds_it(store):
    from auto_research.provenance import ScopedLookup

    a = store.mint(source="lib", kind="result", produced_by="research_toolkit.t.r", toolkit_commit=RECORDED_COMMIT, data="lag of 12.5 ± 3.1 days")
    b = store.mint(source="lib", kind="result", produced_by="research_toolkit.t.r", toolkit_commit=RECORDED_COMMIT, data="virial factor 4.3 ± 1.1 here")
    view = ScopedLookup(store, own_source="lib")
    res = check_bindings(f'{{{{{a.handle} "4.3 ± 1.1"}}}}', view)
    assert f"It does appear in {b.handle}" in res.problems[0]


def test_quote_hint_never_offers_a_text_that_lost_the_sign(store):
    r = store.mint(source="rev", kind="result", produced_by="research_toolkit.t.r", toolkit_commit=RECORDED_COMMIT,
                   data="Cyg X-3 8.3 ± 0.5 22 ± 2 [44]")
    res = check_bindings(f'{{{{{r.handle} "−22 ± 2"}}}}', store)
    assert "without the sign" in res.problems[0] and "closest passage" not in res.problems[0]


def test_sexagesimal_coordinates_are_names(store):
    assert check_bindings("any source at right ascension 00h00m or 12h34m56.7s", store).problems == []


def test_an_input_grounds_only_the_text_that_cites_it(store):
    ask = store.mint_input("Analyse NuSTAR ObsID 30001011002.", kind="human", produced_by="research_request")
    res = check_report_fields({
        "title": "Triage of NuSTAR ObsID 30001011002",
        "follow_up": [f'Re-reduce ObsID {{{{{ask.handle} "30001011002"}}}}'],
    }, store, itemised=(), scope=[ask.handle])
    assert len(res.problems) == 1 and res.problems[0].startswith("title")


def _paper(store, tmp_path):
    from auto_research.provenance import sha256_file

    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF-1.7\nPD = 4.0 plain ascii body")
    return store.mint(source="lib", kind="paper", produced_by="read_paper", path=pdf, title="T",
                      source_path=pdf, source_sha256=sha256_file(pdf))


def test_a_pdf_receipt_has_no_checkable_text(store, tmp_path):
    p = _paper(store, tmp_path)
    assert store.text(p.handle) is None


def test_a_paper_value_must_be_attributed_with_a_locator(store, tmp_path):
    from auto_research.provenance import paper_attributions

    p = _paper(store, tmp_path)
    # one paper citation never exempts the numbers beside it
    res = check_bindings(f"The published PD is 4.0 ± 0.2 % {{{{{p.handle}}}}}.", store)
    assert res.problems and "attributed with where it is in the paper" in res.problems[0]
    # attributed without a locator: refused, naming what to add
    res = check_bindings(f'PD {{{{{p.handle} "4.0 ± 0.2 %"}}}}.', store)
    assert "without saying where" in res.problems[0]
    # attributed with a locator: accepted, and listed for verification against the PDF
    ok = f'PD {{{{{p.handle} "4.0 ± 0.2 %" Table 2}}}} while we measured 3.9 here.'
    res = check_bindings(ok, store)
    assert len(res.problems) == 1 and '"3.9"' in res.problems[0]
    got = paper_attributions(ok, store)
    assert [(a.handle, a.value, a.locator) for a in got] == [(p.handle, "4.0 ± 0.2 %", "Table 2")]


def test_text_after_a_quote_is_refused_unless_the_receipt_is_a_paper(store):
    """Run faraday-refs-20261026: ``{{h "key": 2.71}}`` read ``key`` as the quote and the number as
    a place in a paper — unchecked, and dropped from the page. Only a paper takes a place."""
    r = _result(store, "PD = 4.02 +/- 0.21 %")
    (problem,) = check_bindings(f'{{{{{r.handle} "PD = 4.02 +/- 0.21 %" line 1}}}}', store).problems
    assert 'has text after its quote ("line 1")' in problem
    keyed = _result(store, json.dumps({"pa_deg": 2.719744765227451}))
    (problem,) = check_bindings(f'PA {{{{{keyed.handle} "pa_deg": 2.719744765227451}}}}', store).problems
    assert f"write {{{{{keyed.handle}#/pa_deg}}}}" in problem


def test_a_value_reference_reads_the_returned_value_and_a_typed_copy_is_refused(store):
    from auto_research.provenance.bindings import display_value, render_values

    r = _result(store, json.dumps({"band": {"stat_deg": 9.553035400135778, "n": 7}, "rows": [1, 2]}))
    ok = check_bindings(f"The band limit is {{{{{r.handle}#/band/stat_deg}}}} deg.", store)
    assert ok.problems == [] and ok.cited == [r.handle]
    assert display_value(9.553035400135778) == "9.55"
    assert render_values(f"limit {{{{{r.handle}#/band/stat_deg}}}} deg", store) == (
        f"limit 9.55 [{r.handle}#/band/stat_deg] deg")

    (typed,) = check_bindings(f"The band limit is 9.553035400135778 deg {{{{{r.handle}}}}}.", store).problems
    assert '"9.553035400135778" (' in typed and f"→ {{{{{r.handle}#/band/stat_deg}}}}" in typed
    (rounded,) = check_bindings(f"The band limit is 9.55 deg {{{{{r.handle}}}}}.", store).problems
    assert f"it rounds {{{{{r.handle}#/band/stat_deg}}}}" in rounded
    (quoted,) = check_bindings(f'Limit {{{{{r.handle} "9.553035400135778"}}}} deg.', store).problems
    assert "restates values" in quoted
    (wrong,) = check_bindings(f"Limit {{{{{r.handle}#/band/stat}}}}.", store).problems
    assert "no key 'stat'" in wrong and "n, stat_deg" in wrong
    (whole,) = check_bindings(f"Rows {{{{{r.handle}#/rows}}}}.", store).problems
    assert "points at a list" in whole
    text = _result(store, "PD = 4.02 +/- 0.21 %")
    (plain,) = check_bindings(f"PD {{{{{text.handle}#/pd}}}}.", store).problems
    assert "holds text, not a returned value" in plain
    (printed,) = check_bindings(f"PD 4.02 {{{{{text.handle}}}}}.", store).problems  # a printed value is quoted
    assert f'{{{{{text.handle} "4.02"}}}}' in printed


def test_the_run_store_lives_outside_the_readable_workspace(tmp_path):
    run = tmp_path / "runtime" / "runs" / "abc"
    run.mkdir(parents=True)
    store = ReceiptStore.for_run(run)
    assert run not in store.root.parents and "ledgers" in store.root.parts


def test_the_shell_grounds_nothing_even_arithmetic(store):
    """Human ruling 2026-09-25: bash_exec is not evidence at all — a derived number comes from a
    toolkit tool the analysts request. Echo, write-then-read and ``python -c`` are all refused."""
    from auto_research.provenance.capture import receipt_call

    shell = "mcp.builtin.bash_exec"
    for command, out, prose in (
        ("echo 'PD = 3.7'", "PD = 3.7", "PD is 3.7"),
        ("cat /tmp/x", "4.9", "value 4.9"),
        ("python -c 'print(4.0-3.4)'", "0.6", "the difference is 0.6"),
    ):
        r = receipt_call(store, source="analyst_worker_0", produced_by=shell,
                         args={"command": command}, text=out, failed=False).result
        problems = check_bindings(f"{prose} {{{{{r.handle}}}}}", store).problems
        assert any("shell output" in p for p in problems), (command, problems)
    # a toolkit tool echoing its own parameter (a band edge) grounds as ever
    fit = receipt_call(store, source="analyst_worker_0", produced_by="research_toolkit.xspec_utils.fit",
                       args={"emin": 2, "emax": 8}, text="fit 2-8 keV: PD=4.0", failed=False,
                       commit=RECORDED_COMMIT).result
    assert check_bindings(f'{{{{{fit.handle} "fit 2-8 keV: PD=4.0"}}}}', store).problems == []


@pytest.mark.parametrize("producer,kind,what", [
    ("read_file", "result", "a file you read"), ("list_dir", "result", "a directory listing"),
    ("text_search", "result", "a search result"), ("web_search", "result", "a search result"),
    ("web_fetch", "web", "a web page"), ("report_renderer", "data", "an earlier published report"),
])
def test_what_a_role_read_is_recorded_but_never_evidence(store, tmp_path, producer, kind, what):
    """Human ruling 2026-09-25: only what the analysis produced backs a number."""
    from auto_research.provenance.store import is_evidence

    if kind == "data":
        f = tmp_path / "x.jsonl"
        f.write_text("PD = 4.4")
        r = store.mint(source="rev", kind=kind, produced_by=producer, toolkit_commit=RECORDED_COMMIT, path=f)
    else:
        r = store.mint(source="rev", kind=kind, produced_by=producer, toolkit_commit=RECORDED_COMMIT, data="    31\tPD = 4.4", title="T")
    assert not is_evidence(r)
    cited = check_bindings(f"PD = 4.4 {{{{{r.handle}}}}}", store).problems
    assert any(what in p and "not evidence" in p for p in cited), cited
    # In scope it grounds nothing and raises nothing — including a line-number prefix (R7).
    assert check_bindings("inclination 31 deg", store, scope=[r.handle]).problems


def test_what_counts_as_evidence(store):
    from auto_research.provenance.store import is_evidence

    tool = store.mint(source="w", kind="result", produced_by="research_toolkit.xspec_utils.fit", toolkit_commit=RECORDED_COMMIT, data="x")
    commit = store.mint(source="analyst_lead", kind="commit", produced_by="approve_edit", data="{}")
    request = store.mint_input("Fit ObsID 1.", kind="human", produced_by="research_request")
    brief = store.mint_input("Fit 2-8 keV.")
    human_file = store.mint(source="input", kind="result", produced_by="human_reply", data="3.3")
    assert is_evidence(tool) and is_evidence(commit) and is_evidence(request)
    assert not is_evidence(brief) and not is_evidence(human_file)


def test_a_file_resolving_outside_the_allow_list_is_never_receipted(store, tmp_path, openers):
    """F22: a tool's output -- or a symlink planted in a writable folder -- can name any host file;
    receipting it would put its bytes behind a handle any role can view. Reachable is what the
    unit's opener answers, a regular file and not itself a link (step 3)."""
    from auto_research.provenance import capture

    allowed = tmp_path / "allowed"
    allowed.mkdir()
    secret = tmp_path / "outside" / "credentials.json"
    secret.parent.mkdir()
    secret.write_text("{}")
    planted = allowed / "result.csv"
    planted.symlink_to(secret)
    honest = allowed / "honest.csv"
    honest.write_text("a,b\n")
    beyond = tmp_path / "outside" / "folder"  # a products folder the unit's reach leaves out
    beyond.mkdir()
    (beyond / "t.csv").write_text("a\n")

    def mint(folder, *paths):
        declared, _ = capture.parse_products([{"path": str(p), "caption": p.name} for p in paths])
        return capture.receipt_call(
            store, source="analyst_worker_0", produced_by="research_toolkit.x_utils.t",
            args={}, text="wrote", failed=False, products=declared, products_dir=folder,
            opener=openers(allowed),
        )

    out = mint(allowed, planted, honest)
    receipted = {str(r.path) for r in out.products}
    assert receipted == {str(honest.resolve())}
    assert any("result.csv" in note and "through a link" in note for note in out.notes)
    out = mint(beyond, beyond / "t.csv")
    assert out.products == [] and any("could not be read inside your reach" in note for note in out.notes)


def test_a_figure_that_is_a_symlink_is_dropped_not_receipted(store, tmp_path, openers):
    from auto_research.provenance import capture
    from auto_research.schemas.figures import FigureRef

    real = tmp_path / "real.png"
    real.write_bytes(b"\x89PNG")
    link = tmp_path / "plot.png"
    link.symlink_to(real)
    fig = FigureRef.model_validate({"path": str(link), "caption": "c", "mime_type": "image/png",
                                    "produced_by": "t", "created_at": "2026-10-06T00:00:00Z",
                                    "sha256": "0" * 64})
    out = capture.receipt_call(store, source="w", produced_by="research_toolkit.x_utils.t",
                               args={}, text="ok", failed=False, figures=[fig], products_dir=tmp_path,
                               opener=openers(tmp_path))
    assert out.figures == [] and any("through a link" in n for n in out.notes)


def test_a_receipted_file_is_read_once_checked_and_a_change_is_sent_with_an_alert(tmp_path):
    """F26 (human ruling 2026-10-06): read the bytes once, hash those; changed → still used,
    with a model-visible note and an alert; a symlink → not read at all, alerted."""
    from auto_research.provenance import store as S

    alerts: list[tuple[str, dict]] = []
    token = S._DRIFT_SINK.set(lambda summary, data: alerts.append((summary, data)))
    try:
        fig = tmp_path / "plot.png"
        fig.write_bytes(b"original")
        receipted = S.sha256_bytes(b"original")
        same = S.read_receipted(fig, receipted)
        assert same.data == b"original" and same.note is None and not alerts

        fig.write_bytes(b"swapped after minting")
        changed = S.read_receipted(fig, receipted, label="w0:f1")
        assert changed.data == b"swapped after minting" and changed.changed
        assert "w0:f1" in changed.note and len(alerts) == 1

        secret = tmp_path / "secret"
        secret.write_bytes(b"token")
        fig.unlink()
        fig.symlink_to(secret)
        linked = S.read_receipted(fig, receipted)
        assert linked.data is None and "symlink" in linked.note and len(alerts) == 2
    finally:
        S._DRIFT_SINK.reset(token)


def test_a_figure_changed_after_its_receipt_reaches_the_model_with_a_note(tmp_path):
    from auto_research.models.providers import _media
    from auto_research.provenance.store import sha256_bytes
    from auto_research.schemas.figures import FigureRef

    png = tmp_path / "p.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\nAAAA")
    ref = FigureRef.model_validate({"path": str(png), "caption": "c", "mime_type": "image/png",
                                    "produced_by": "t", "created_at": "2026-10-06T00:00:00Z",
                                    "sha256": sha256_bytes(b"something else")})
    data, note = _media._read_item(_media.MediaItem(ref, True, png, "image/png"))
    assert data == png.read_bytes() and note and "differs from its receipt" in note


def test_a_folder_on_the_path_swapped_for_a_symlink_is_not_followed(tmp_path):
    """O_NOFOLLOW alone checks only the last component; every folder on the path is checked."""
    from auto_research.provenance import store as S

    figs = tmp_path / "w" / "figs"
    figs.mkdir(parents=True)
    (figs / "a.png").write_bytes(b"plot")
    receipted = S.sha256_bytes(b"plot")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "a.png").write_bytes(b"SECRET")
    (figs / "a.png").unlink()
    figs.rmdir()
    figs.symlink_to(elsewhere)
    read = S.read_receipted(figs / "a.png", receipted)
    assert read.data is None and "symlink" in read.note


def test_the_drift_alert_reaches_the_run_monitor_once_even_from_a_thread(tmp_path):
    import asyncio
    import json as _json

    from auto_research.monitor import RunMonitor
    from auto_research.provenance import store as S

    ledger = tmp_path / "monitor.jsonl"
    fig = tmp_path / "f.png"
    fig.write_bytes(b"new")

    async def run() -> None:
        monitor = RunMonitor(run_id="r", jsonl_path=ledger)
        S.install_drift_alert(monitor)
        try:
            S.read_receipted(fig, S.sha256_bytes(b"old"))  # on the loop
            await asyncio.to_thread(S.read_receipted, fig, S.sha256_bytes(b"old"))  # off it
            fig.write_bytes(b"newer")
            await asyncio.to_thread(S.read_receipted, fig, S.sha256_bytes(b"old"))
            await asyncio.sleep(0.05)
        finally:
            S.install_drift_alert(None)

    asyncio.run(run())
    events = [_json.loads(l) for l in ledger.read_text().splitlines() if "receipt.drift" in l]
    assert len(events) == 2  # one per (file, bytes): the repeat of the same change is not re-alerted


def test_a_citation_whose_bytes_changed_is_refused(store, tmp_path):
    from auto_research.provenance import check_bindings

    data = tmp_path / "t.csv"
    data.write_text("PD,4.0\n")
    r = store.mint(source="analyst_worker_0", kind="data",
                   produced_by="research_toolkit.x_utils.t", toolkit_commit=RECORDED_COMMIT, path=data)
    data.write_text("PD,9.9\n")
    problems = check_bindings(f"PD is 9.9 {{{{{r.handle}}}}}", store).problems
    assert any("no longer match" in p for p in problems), problems


def test_a_citation_check_reads_the_receipt_once(store, tmp_path, monkeypatch):
    """The bytes checked against the receipt are the bytes the quote is matched in (F26)."""
    from auto_research.provenance import check_bindings

    data = tmp_path / "t.csv"
    data.write_text("PD,4.0\n")
    r = store.mint(source="analyst_worker_0", kind="data",
                   produced_by="research_toolkit.x_utils.t", toolkit_commit=RECORDED_COMMIT, path=data)
    calls = []
    real_read = store.read
    monkeypatch.setattr(store, "read", lambda h: calls.append(h) or real_read(h))
    monkeypatch.setattr(store, "verify", lambda h: pytest.fail("a second, separate check"))
    monkeypatch.setattr(store, "text", lambda h: pytest.fail("a second, separate read"))
    assert check_bindings(f'PD is {{{{{r.handle} "PD,4.0"}}}}', store).problems == []
    assert calls == [r.handle]


def test_a_parsed_document_cache_under_a_symlinked_root_keeps_its_figures(tmp_path, monkeypatch):
    """Crops cached under a configured spelling through a link (/data -> /nfsdata1) are read back
    component by component; the cache root is resolved so they are not refused."""
    from auto_research.models.providers import _doc_parse, _media
    from auto_research.provenance.store import sha256_bytes
    from auto_research.schemas import DocumentRef
    from auto_research.schemas.figures import FigureRef

    real = tmp_path / "real_cache"
    real.mkdir()
    link = tmp_path / "linked_cache"
    link.symlink_to(real)
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 x")
    doc = DocumentRef(path=pdf, title="p", mime_type="application/pdf",
                      created_at="2026-10-06T00:00:00Z", sha256=sha256_bytes(pdf.read_bytes()))

    def fake_docling(document, base, *, data):
        base.mkdir(parents=True, exist_ok=True)
        crop = base / "fig_001.png"
        crop.write_bytes(b"\x89PNG crop")
        ref = FigureRef(path=crop, caption="c", mime_type="image/png", produced_by="docling",
                        created_at="2026-10-06T00:00:00Z", sha256=sha256_bytes(crop.read_bytes()))
        return _doc_parse.ParsedDocument(text="t", figures=(ref,), truncated=False)

    monkeypatch.setattr(_doc_parse, "_run_docling", fake_docling)
    parsed = _doc_parse.parse_document(doc, root=link)
    (crop,) = parsed.figures
    data, note = _media._read_item(_media.MediaItem(crop, True, crop.path, "image/png"))
    assert data == b"\x89PNG crop" and note is None


def test_a_reference_to_a_flagged_result_is_refused(store):
    bad = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.tk.fit", toolkit_commit=RECORDED_COMMIT,
                     data=json.dumps({"pd": 4.02}), failed=True)
    (problem,) = check_bindings(f"PD {{{{{bad.handle}#/pd}}}}.", store).problems
    assert "marked failed" in problem


def test_a_key_with_spaces_and_a_whole_value_are_referenced_and_leftover_markup_is_refused(store):
    from auto_research.provenance.bindings import render_values

    banded = _result(store, json.dumps({"2-3 keV": {"q": 0.012345}}))
    assert check_bindings(f"q is {{{{{banded.handle}#/2-3 keV/q}}}}.", store).problems == []
    (copied,) = check_bindings(f"q is 0.012345 {{{{{banded.handle}}}}}.", store).problems
    assert f"{{{{{banded.handle}#/2-3 keV/q}}}}" in copied
    whole = _result(store, json.dumps(4.0213))
    assert check_bindings(f"PD {{{{{whole.handle}#}}}} %.", store).problems == []
    assert render_values(f"PD {{{{{whole.handle}#}}}} %", store) == f"PD 4.02 [{whole.handle}#] %"
    for bad in (f"PD {{{{{whole.handle} / pd}}}} %.", "PD {{lib:p1 12.5 Table 2}}."):
        problems = check_bindings(bad, store).problems
        assert any("markup the check reads as nothing" in p for p in problems), bad
    own = check_bindings("PD {{self:r1#/pd}} %.", store, own_source=whole.source).problems
    assert any("self:r1, which is not a receipt of this run" in p for p in own)  # never the writer's r1


def test_honest_restatements_are_not_copies(store):
    request = store.mint_input("Fit ObsID 1200120101 at 8.60 kpc.", kind="human", produced_by="research_request")
    r = _result(store, json.dumps({"obsid": 1200120101, "d": 8.6, "channels": 1024, "year": 2023.0}))
    text = f"ObsID 1200120101 at 8.60 kpc {{{{{request.handle}}}}} uses 1024 channels {{{{{r.handle}}}}}."
    assert not [p for p in check_bindings(text, store).problems if "types values" in p]


def test_a_rounded_hint_names_a_cited_result_and_only_when_one_fits(store):
    """A typed number is refused whatever it sits beside; the rounding hint reads only the results
    the text cites (the scope is too large to search per number, review 2026-11-03)."""
    cited = _result(store, json.dumps({"pd": 0.4712}))
    other = _result(store, json.dumps({"chi2": 0.5123}))
    (alone,) = check_bindings(f"PD is 0.47 {{{{{cited.handle}}}}}.", store, scope=[other.handle]).problems
    assert f"it rounds {{{{{cited.handle}#/pd}}}}" in alone
    (scoped,) = check_bindings(f"PD is 0.51 {{{{{cited.handle}}}}}.", store, scope=[other.handle]).problems
    assert "it rounds" not in scoped
    twin = _result(store, json.dumps({"x": 0.4749}))
    (ambiguous,) = check_bindings(f"PD is 0.47 {{{{{cited.handle}}}}} {{{{{twin.handle}}}}}.", store).problems
    assert "it rounds" not in ambiguous


def test_a_report_handed_to_a_model_keeps_its_quotes_and_attributions_whole(store):
    from types import SimpleNamespace

    from auto_research.agents.roles import _for_reader
    from auto_research.schemas import AnalystReport

    r = _result(store, json.dumps({"slope": 1.2714}))
    finding = (f'PD {{{{lib:p3 "4.0 ± 0.2 %" Table 2}}}}; slope {{{{{r.handle} "slope = 1.27"}}}}; '
               f"fit {{{{{r.handle}#/slope}}}} {{{{{r.handle}}}}}")
    read = _for_reader(AnalystReport(summary="s", findings=[finding], status="succeeded"), store)
    assert read["findings"] == [
        f'PD {{{{lib:p3 "4.0 ± 0.2 %" Table 2}}}}; slope {{{{{r.handle} "slope = 1.27"}}}}; '
        f"fit 1.27 [{r.handle}#/slope] {{{{{r.handle}}}}}"]


def test_a_written_source_tag_is_refused_since_it_would_pass_for_a_rendered_reference(store):
    """Review 2026-11-03: "2.72 [h#/k]" is how the runtime shows a referenced value to a reader; a
    writer typing it would pass a typed number off as one."""
    r1 = _result(store, json.dumps({"fit": {"kT": 9.9912}}))
    r2 = _result(store, "chi2 = 2.72")
    problems = check_bindings(f"kT = 2.72 [{r1.handle}#/fit/kT], fit quality {{{{{r2.handle}}}}}.", store).problems
    assert any("markup the check reads as nothing" in p and "{{handle#/key}}" in p for p in problems)



def test_the_retired_bracket_citation_is_refused_with_the_one_to_write(store):
    """User ruling 2026-11-03: one citing syntax. A written ``[handle]`` is markup the check reads
    as nothing, answered with the ``{{handle}}`` form."""
    r = _result(store, "The fit converged.")
    (problem,) = check_bindings(f"The fit converged [{r.handle}].", store).problems
    assert f"`[{r.handle}]`" in problem and "a whole result is {{handle}}" in problem
    assert check_bindings(f"The fit converged {{{{{r.handle}}}}}.", store).problems == []


def test_a_paper_locator_holds_a_place_and_nothing_else(store, tmp_path):
    """Review 2026-11-03: text after a paper's quote was masked from the number scan."""
    p = _paper(store, tmp_path)
    for place in ("Table 2", "Fig. 3b", "Eq. 4", "§2.1", "p. 7", "Table 2, row 3", "Figs. 2–4"):
        assert check_bindings(f'PD {{{{{p.handle} "4.0 ± 0.2 %" {place}}}}}.', store).problems == [], place
    (escape,) = check_bindings(f'{{{{{p.handle} "4.0 ± 0.2 %" Table 2, and our PD is 4.02 per cent}}}}', store).problems
    assert "holds more than a place" in escape


def test_an_ordinal_never_swallows_a_decimal_and_a_bare_short_quote_binds_nothing(store):
    r = _result(store, "n = 3 bins; trial 4 of 5")
    for text in ("trial 4.02 per cent", "DU 4.02", "step 2.41"):
        assert any("types numbers outside a citation" in p for p in check_bindings(text, store).problems), text
    assert check_bindings("in trial 4 of the scan", store).problems == []
    (bare,) = check_bindings(f'a {{{{{r.handle} "3"}}}} sigma limit', store).problems
    assert "is a bare number" in bare
    (hint,) = check_bindings(f"a 3 sigma limit {{{{{r.handle}}}}}", store).problems
    assert f'{{{{{r.handle} "3"}}}}' not in hint  # no quote suggested for a number a receipt holds by chance


def test_every_bracket_holding_a_handle_is_retired_markup(store):
    a, b = _result(store, "x"), _result(store, "y")
    for text in (f"see [{a.handle}, {b.handle}]", f"see [ {a.handle} ]", f"see [{a.handle}; table]"):
        assert any("markup the check reads as nothing" in p for p in check_bindings(text, store).problems), text


def test_scope_is_read_only_when_a_number_needs_a_citation(store, monkeypatch):
    from auto_research.provenance.bindings import _Resolved

    seen = []
    real = _Resolved.entry
    monkeypatch.setattr(_Resolved, "entry", lambda self, h: seen.append(h) or real(self, h))
    scope = [_result(store, f"v {i}.5").handle for i in range(5)]
    assert check_bindings("No number here.", store, scope=scope).problems == []
    assert seen == []


# -- roles on receipts (value boxes, row 3) ------------------------------------------------------


def _listing_call(tmp_path, arguments=None, returns="navigation"):
    """A toolkit call through the production guard (``guard_toolkit_call``) of a tool whose manifest
    declares its whole output a listing; its store, and the guard's answer."""
    import asyncio

    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_toolkit_call
    from tests.test_guard_tool_wrapper import UNIT, _Backend

    cwd = tmp_path / UNIT
    cwd.mkdir(parents=True, exist_ok=True)
    store = ReceiptStore(tmp_path / "receipts")
    from tests.test_guard_tool_wrapper import _NO_OUTPUT

    backend = _Backend(returns=returns, manifest=_NO_OUTPUT)  # a listing writes no products
    out = asyncio.run(guard_toolkit_call(backend, "make", arguments or {},
                                         Scope(store=store, source=UNIT, cwd=cwd)))
    return store, backend, out


def test_a_listing_tools_result_is_navigation_refused_by_its_name_when_cited(tmp_path):
    """A result of a tool declaring ``returns: "navigation"`` is no evidence (``is_evidence``): cited
    as a value or a quote it is refused as "a listing a tool returned"; passed to a later call by
    ``$ref`` it is refused the same way and the call never runs. The same call of a tool declaring
    roles grounds the value."""
    from auto_research.provenance.store import is_evidence

    store, backend, out = _listing_call(tmp_path)
    assert not out.is_error, out.text
    (result,) = store.receipts(kind="result")
    assert not is_evidence(result)
    for text in (f"Ratio {{{{{result.handle}#/ratios/0}}}}.", f'It printed {{{{{result.handle} "made"}}}}.'):
        problems = check_bindings(text, store, own_source=result.source).problems
        assert any(f"cites {result.handle}, a listing a tool returned" in p for p in problems), problems

    import asyncio

    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_toolkit_call

    again = asyncio.run(guard_toolkit_call(backend, "make", {"ratios": {"$ref": f"{result.handle}#/ratios"}},
                                           Scope(store=store, source=result.source, cwd=tmp_path / result.source)))
    assert again.is_error and f"{result.handle} is a listing a tool returned, a place to look" in again.text
    assert len(backend.calls) == 1

    measured, _, _ = _listing_call(tmp_path / "roles", returns={"$stdout": "measured", "/ratios": "measured"})
    (grounded,) = measured.receipts(kind="result")
    assert is_evidence(grounded)
    assert check_bindings(f"Ratio {{{{{grounded.handle}#/ratios/0}}}}.", measured, own_source=grounded.source).problems == []


def test_a_receipt_minted_before_roles_loads_with_none_declared(tmp_path):
    """A receipts line written before ``returns``/``defaulted`` existed replays: no roles declared,
    nothing defaulted, still evidence, and a citation of it checks as before (tmp_value_boxes §2.7:
    read by value)."""
    from auto_research.provenance.store import is_evidence

    root = tmp_path / "receipts"
    old = _result(ReceiptStore(root), "PD 2.5 per cent")
    lines = (root / "receipts.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines]
    for row in rows:
        row.pop("returns"), row.pop("defaulted")
    (root / "receipts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    replayed = ReceiptStore(root).get(old.handle)
    assert (replayed.returns, replayed.defaulted) == ({}, [])
    assert is_evidence(replayed)
    assert check_bindings(f'{{{{{old.handle} "PD 2.5"}}}} per cent.', ReceiptStore(root)).problems == []

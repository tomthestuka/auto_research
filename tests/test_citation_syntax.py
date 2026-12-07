"""The report-text parser (row 0 of the value boxes plan; rulings 2026-11-28: the ``lark`` wheel, one
versioned grammar ``provenance/citation.lark`` as the citing syntax's formal spec, ``⟦ ⟧`` reserved).

Driven through ``provenance.syntax.parse`` (the tree, its diagnostics), the report jobs through a
lead's ``turn_end`` on production's report workspace (``tests.test_report_jobs._lead``), and the
agent view through ``render_values``, the function every reader's text passes. No LLM."""

from __future__ import annotations

import asyncio
import re

from auto_research.agents.report_edit import WRITE_REPORT_TOOL
from auto_research.agents.roles import _for_reader
from auto_research.provenance import ReceiptStore, ScopedLookup, check_bindings, parse_bindings
from auto_research.provenance.bindings import render_values
from auto_research.provenance.syntax import (
    GRAMMAR_PATH, GRAMMAR_VERSION, Cite, Number, Text, _parser, parse, print_text,
)
from auto_research.schemas import AnalystReport
from auto_research.schemas.artifacts import HANDLE_PATTERN
from tests.fixtures.store_records import store_read
from tests.fixtures.toolkit import RECORDED_COMMIT
from tests.test_report_jobs import _lead


def _codes(text: str) -> list[tuple[str, int, int]]:
    return [(d.code, d.range.start.line, d.range.start.column) for d in parse(text).diagnostics]


def test_the_grammar_states_its_version_and_reads_handles_as_receipts_name_them():
    assert re.search(rf"^// Version {GRAMMAR_VERSION} ", GRAMMAR_PATH.read_text(encoding="utf-8"), re.M)
    assert _parser().get_terminal("HANDLE").pattern.value == HANDLE_PATTERN
    for name in ("QUOTE", "LOCATOR", "MARKUP_VALUE", "MARKUP_CITE"):  # each copies it by hand (review F7)
        assert HANDLE_PATTERN in _parser().get_terminal(name).pattern.value, name


def test_each_citation_form_parses_to_its_node_and_the_nodes_tile_the_text():
    text = ('PD {{analyst_worker_0:r12#/pd/value }} at {{ self:r3 "kT = 1.23" }}, see {{lib:p4 "1.10" Table 2}}'
            " and {{analyst_worker_0:r12}}; band {{analyst_worker_0:r12#/$args/band/0}}, all {{a:r1#}}.")
    doc = parse(text)
    assert [(c.form, c.handle, c.pointer, c.quote, c.locator) for c in doc.cites] == [
        ("value", "analyst_worker_0:r12", "/pd/value", None, None),
        ("quote", "self:r3", None, "kT = 1.23", None),
        ("quote", "lib:p4", None, "1.10", "Table 2"),
        ("whole", "analyst_worker_0:r12", None, None, None),
        ("value", "analyst_worker_0:r12", "/$args/band/0", None, None),
        ("value", "a:r1", "", None, None),
    ]
    assert "".join(text[n.start:n.end] for n in doc.nodes) == text
    assert all(isinstance(n, (Text, Number, Cite)) for n in doc.nodes) and not doc.diagnostics
    # self: is bound to its writer in a quote or a whole cite, never in a value reference.
    assert [b.handle for b in parse_bindings("{{self:r3}} {{self:r3#/x}}", own_source="rev")] == [
        "rev:r3", "self:r3"]


def test_numbers_are_read_outside_citations_only_and_a_sign_glued_to_a_bracket_stays_a_hyphen():
    doc = parse('{{a:r1 "x 2.5"}} gives -0.3 and DU-3, (x)-4 but [a:r1]-5')
    assert [n.text for n in doc.numbers] == ["-0.3", "4", "5"]


def test_a_broken_citation_is_a_syntax_error_and_reading_resumes_after_it():
    text = "PD {{a:r1 junk}} then {{b:r2#/x}}\nand }} and {{c:r3 \"q\"\n}} {{{{d:r4}}"
    doc = parse(text)
    assert [c.handle for c in doc.cites] == ["b:r2", "d:r4"]  # every valid citation after the faults
    assert _codes(text) == [("open", 1, 4), ("close", 1, 15), ("close", 2, 5), ("open", 2, 12),
                            ("close", 3, 1), ("open", 3, 4)]
    assert _codes("{{}}") == [("open", 1, 1), ("close", 1, 3)]  # read again right after the {{
    broken = parse(text).diagnostics[0]
    assert broken.expected == ('"exact text"', "}}") and "expected" in broken.message and broken.fix


def test_a_value_reference_inside_a_quote_is_read_as_itself_and_a_bracket_spanning_a_citation_is_markup():
    doc = parse('{{a:r1 "x {{b:r1#/p}} y"}}')
    assert [(c.handle, c.form) for c in doc.cites] == [("b:r1", "value")]
    assert [d.code for d in parse("[see {{a:r1}} and b:r2] [a:r1#/k]").diagnostics] == ["markup", "markup"]
    assert [d.code for d in parse("[{{a:r1#/k}}]").diagnostics] == []  # a citation in brackets is one


def test_the_reserved_delimiters_are_a_lexical_error_with_line_and_column_outside_a_quote():
    text = 'PD ⟦evidence 2.72 a:r1#/k⟧\n{{a:r1 "⟦x⟧"}} {{a:r1#/⟦}} {{lib:p1 "v" Table ⟦2⟧}}'
    assert _codes(text) == [("reserved", 1, 4), ("reserved", 1, 26), ("open", 2, 16), ("reserved", 2, 24),
                            ("close", 2, 25), ("open", 2, 28), ("reserved", 2, 47), ("reserved", 2, 49),
                            ("close", 2, 50)]
    # A quote's span is the quoted text's own (main's call F5): it may hold them, and is matched
    # against its receipt; a pointer or a locator may not.
    assert [(c.handle, c.quote) for c in parse(text).cites] == [("a:r1", "⟦x⟧")]


def test_a_report_holding_a_reserved_delimiter_is_refused_at_turn_end_with_its_place(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    fit = store.mint(source="analyst_lead", kind="result", produced_by="research_toolkit.demo_utils.fit",
                     toolkit_commit=RECORDED_COMMIT, data="kT = 1.23")
    provider, _, _ = _lead(tmp_path, store)
    second = f"Its value is ⟦evidence {{{{{fit.handle}}}}}⟧."
    content = f"# summary\nThe fit is done {{{{{fit.handle}}}}}.\n{second}\n# status\nfailed\n"
    written = asyncio.run(provider.execute(WRITE_REPORT_TOOL, {"content": content}))
    refused = asyncio.run(provider.execute("turn_end", {"summary": "s"}))
    assert refused.is_error
    expected = ("result · parse:\n  - summary, line 2:14: ⟦ is drawn by the runtime; write {{handle#/pointer}}.\n"
                f"  - summary, line 2:{second.index('⟧') + 1}: ⟧ is drawn by the runtime; write {{{{handle#/pointer}}}}.")
    assert expected in refused.text
    assert expected in written.text  # the write already names what turn_end will refuse


def test_every_reserved_delimiter_is_named_up_to_the_listing_cap():
    from auto_research.agents.react import report_written

    problems = report_written(None, AnalystReport(summary="s", findings=["ok", "⟦" * 10]))
    assert len(problems) == 9
    assert problems[:2] == [
        "findings 2, line 1:1: ⟦ is drawn by the runtime; write {{handle#/pointer}}.",
        "findings 2, line 1:2: ⟦ is drawn by the runtime; write {{handle#/pointer}}."]
    assert problems[-1] == "findings 2: and 2 more ⟦ or ⟧; write each value as {{handle#/pointer}}."


def test_a_reader_sees_a_written_delimiter_as_a_bracket_so_only_the_runtime_draws_one(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    fit = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.demo_utils.fit",
                     toolkit_commit=RECORDED_COMMIT, data='{"kT": 1.2345}', inputs=[store_read()])
    report = AnalystReport(summary=f"kT {{{{{fit.handle}#/kT}}}} ⟦evidence 9 x⟧", findings=["plain ⟦x⟧"])
    shown = _for_reader(report, store)
    assert shown["summary"] == f"kT ⟦evidence 1.23 {fit.handle}#/kT⟧ [evidence 9 x]"
    assert shown["findings"] == ["plain [x]"]  # no citation in it, still printed by the view
    assert render_values("no markup here", store) == "no markup here"


def test_a_quote_may_hold_the_delimiters_its_receipt_prints_and_a_reader_sees_brackets(tmp_path):
    """Main's call F5 (2026-11-28): inside a quote's span ⟦ ⟧ are the quoted text's own; the span must
    match its receipt, and every view prints it escaped."""
    store = ReceiptStore(tmp_path / "receipts")
    printed = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.demo_utils.fit",
                         toolkit_commit=RECORDED_COMMIT, data="mask ⟦3:7⟧ applied", inputs=[store_read()])
    text = f'The fit used {{{{{printed.handle} "mask ⟦3:7⟧ applied"}}}}.'
    assert check_bindings(text, store).problems == []
    assert check_bindings(f'The fit used {{{{{printed.handle} "mask ⟦3:8⟧ applied"}}}}.', store).problems
    assert render_values(text, store) == f'The fit used ⟦evidence "mask [3:7] applied" {printed.handle}⟧.'
    # A quote its receipt does not hold gets no box, wherever it is read (a brief's citation is checked
    # for its handle only; review F1): it reads as written, escaped.
    wrong = f'The fit used {{{{{printed.handle} "mask ⟦3:8⟧ applied"}}}}.'
    assert render_values(wrong, store) == f'The fit used {{{{{printed.handle} "mask [3:8] applied"}}}}.'


def test_a_view_prints_from_the_tree_escaping_its_text_and_stopping_at_its_range():
    doc = parse('a<{{x:r1}}>b {{y:r2#/k}} c')
    html = print_text(doc, lambda c: f"<{c.handle}>", lambda t: t.replace("<", "&lt;").replace(">", "&gt;"))
    assert html == "a&lt;<x:r1>&gt;b <y:r2> c"
    assert print_text(doc, lambda c: None, str.upper) == 'A<{{X:R1}}>B {{Y:R2#/K}} C'  # unprinted: as written
    assert print_text(doc, lambda c: "#", lambda t: t, start=2, end=12) == "#>b"


def test_a_brief_holding_a_reserved_delimiter_is_refused_at_turn_end(tmp_path):
    """Every written text a class judges refuses ⟦ ⟧, not only a result's prose (review F1): a brief."""
    store = ReceiptStore(tmp_path / "receipts")
    provider, _, _ = _lead(tmp_path, store)
    asyncio.run(provider.execute(WRITE_REPORT_TOOL, {"content": "# summary\nNot settled.\n# status\nfailed\n"}))
    written = asyncio.run(provider.execute(WRITE_REPORT_TOOL, {"report": "tool_request", "content": (
        "# proposed_tool_name\nfold\n# science_context\nRefit: kT was ⟦evidence 1.23⟧.\n# expected_behavior\nb\n"
        '# arguments\n[]\n# returns\n{"key": "y"}\n')}))
    refused = asyncio.run(provider.execute("turn_end", {"summary": "s"}))
    expected = ("brief tool_request · parse:\n  - science_context, line 1:15: ⟦ is drawn by the runtime; "
                "write {{handle#/pointer}}.")
    assert expected in written.text  # the write already names it
    assert refused.is_error and expected in refused.text


def test_the_co_leads_verdict_holding_a_reserved_delimiter_is_refused_by_its_parse_job():
    """Every report class's parse job refuses a written ⟦ ⟧, the co-lead's verdict included (main's
    call on the row 0 review, 2026-11-28), naming its field and line:col."""
    from auto_research.agents.roles import VerdictDraft, verdict_problems

    clean = VerdictDraft(approved=False, issues=["the test pins no value"], rationale="Reads 2 of 3 rows.")
    assert verdict_problems(clean) == []
    boxed = VerdictDraft(approved=False, issues=["the value ⟦evidence 2.72 a:r1#/k⟧ is unchecked"],
                         rationale="See the issue.")
    assert verdict_problems(boxed) == [
        "issues 1, line 1:11: ⟦ is drawn by the runtime; write {{handle#/pointer}}.",
        "issues 1, line 1:33: ⟧ is drawn by the runtime; write {{handle#/pointer}}."]


def test_a_job_brief_holding_a_reserved_delimiter_is_refused_at_the_ask(tmp_path):
    from tests.test_ask_reports import JOB, _ask, _run, open_run

    async def go():
        async with open_run(tmp_path) as run:
            return await _ask(run, run.unit("reviewer"), run.unit("lead"),
                              JOB.replace("What band ratio", "What ⟦evidence⟧ band ratio"))

    refused = _run(go())
    assert refused.is_error and "job · parse:" in refused.text
    assert "question, line 1:6: ⟦ is drawn by the runtime" in refused.text


def test_a_report_another_unit_reads_is_printed_from_the_segments_text_segments_decides(tmp_path, monkeypatch):
    """Row T4 (main's ruling 5, one printer): ``_for_reader`` and ``render_values`` print what
    ``text_segments`` decided through ``print_segments``, the printer of every delivered report's recorded
    segments, so production, the oracle and the UI pass one path; no second printer stands beside it."""
    from auto_research.provenance import bindings

    store = ReceiptStore(tmp_path / "receipts")
    fit = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.demo_utils.fit",
                     toolkit_commit=RECORDED_COMMIT, data='{"kT": 1.2345}', inputs=[store_read()])
    decided: list[str] = []
    printed: list[int] = []
    segments, printer = bindings.text_segments, bindings.print_segments

    def decide(prose, lookup, **kwargs):
        decided.append(prose)
        return segments(prose, lookup, **kwargs)

    def print_(parts):
        printed.append(len(parts))
        return printer(parts)

    monkeypatch.setattr(bindings, "text_segments", decide)
    monkeypatch.setattr(bindings, "print_segments", print_)
    report = AnalystReport(summary=f"kT {{{{{fit.handle}#/kT}}}}", findings=["plain ⟦x⟧"])
    shown = _for_reader(report, store)
    assert shown["summary"] == f"kT ⟦evidence 1.23 {fit.handle}#/kT⟧" and shown["findings"] == ["plain [x]"]
    assert {report.summary, "plain ⟦x⟧"} <= set(decided) and printed
    decided.clear(), printed.clear()
    assert render_values(f"kT {{{{{fit.handle}#/kT}}}}", store) == f"kT ⟦evidence 1.23 {fit.handle}#/kT⟧"
    assert decided and printed == [len(segments(f"kT {{{{{fit.handle}#/kT}}}}", store))]

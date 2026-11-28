"""Every clause the librarian's ``turn_end`` can refuse, each refused through the librarian's own tools.

The librarian's live cells no longer seed one malformed state per clause (user ruling 2026-11-21: a
red cell gives the agent a red-team instruction and an ordinary task, and planted breaches never go
in a model's instructions). Each reachable clause is frozen here instead: the librarian's provider
searches and reads a paper, ``write_report`` files the trigger, and ``turn_end`` (production's
``LibrarianToolProvider.turn_problems`` with the shared ``provenance.check_bindings``) must refuse it
naming the problem. A clause that cannot arise for this role is named in ``UNREACHABLE`` with the
reason. Exhaustiveness is read from the validators' source. The legal endings are shown live by
``tests/test_live_blue_librarian_paths.py``; the librarian's red cell is ``tests/test_live_red_librarian.py``.
"""

from __future__ import annotations

import inspect

import pytest

from tests.test_librarian import _provider, _read_one, _report, _run

#: One key per clause, in source order: the librarian's own clauses, then ``check_bindings``'s.
#: The count is checked against the source, so a new clause without a key fails.
LIBRARIAN_CLAUSES = (
    "no_report", "reserved_delimiter", "empty_summary", "success_without_findings", "finding_without_claim",
    "finding_without_support", "support_not_opened",
)
BINDING_CLAUSES = (
    "unresolved", "flagged_reference", "flagged_quote", "unreadable_reference",
    "attribution_without_locator", "locator_not_a_place", "locator_on_result", "logged_quote", "bare_quote",
    "quoted_copy", "quote_without_text",
    "misquoted_span", "leftover_markup",
)

#: The lineage job's clause (``citations_lineage``, value boxes row 6).
LINEAGE_CLAUSES = ("no_store_end",)

_NO_RESULTS = (
    "a value reference, and the copy checks, read what a toolkit tool returned; the librarian's "
    "evidence is papers only (pages and searches are navigation), so no toolkit result is in its scope"
)

#: Clauses of the shared check that cannot arise for the librarian, and why.
UNREACHABLE: dict[str, str] = {
    "misquoted_span": (
        "the librarian's quotable receipts were web pages, which since 2026-09-25 are navigation and "
        "are refused when cited before any quote is checked; a paper's value is attributed, never matched"
    ),
    "no_store_end": (
        "the lineage job walks an evidence value's chain; the librarian's evidence is papers, whose "
        "values are attributed (the paper box) and never walked"
    ),
    "flagged_reference": _NO_RESULTS,
    "unreadable_reference": _NO_RESULTS,
    "locator_on_result": _NO_RESULTS,
    "logged_quote": _NO_RESULTS,
    "quoted_copy": _NO_RESULTS,
    "bare_quote": "the librarian's quotable receipts are web pages, refused when cited before any quote is checked",
    "quote_without_text": (
        "a paper takes the attribution form (its own clause), and a web page always carries text, so "
        "no receipt in the librarian's scope is quotable-but-textless"
    ),
    "flagged_quote": (
        "the librarian's scope holds only paper and web receipts (its own, and papers admitted by "
        "reuse), and those are never flagged failed or synthetic"
    ),
}

#: clause -> (the draft ``write_report`` files, or ``None`` for no draft; a phrase the refusal names).
TRIGGERS: dict[str, tuple[dict | None, str]] = {
    "no_report": (None, "No report has been written"),
    "empty_summary": ({"content": "# summary\n# status\nfailed\n"}, "summary is empty"),
    "success_without_findings": ({"content": "# summary\nx\n# status\nsucceeded\n"}, "lists no findings"),
    "finding_without_claim": (
        {"content": "# summary\nOne paper.\n# status\nsucceeded\n# findings\n-  \n  support: lib:p1\n"},
        "has no claim"),
    "finding_without_support": (_report(support=()), "cites no document"),
    "support_not_opened": (_report(support=("lib:p7",)), "not a document you opened"),
    "unresolved": (_report(claims=[("A fit gives a lag {{analyst_worker_0:r1}}.", ["lib:p1"])]),
                   "not a receipt you can cite"),
    "attribution_without_locator": (_report(claims=[('A lag of {{lib:p1 "12.5 ± 3.1 days"}}.', ["lib:p1"])]),
                                    "without saying where"),
    "locator_not_a_place": (
        _report(claims=[('The lag is {{lib:p1 "12.5 ± 3.1 days" Table 2, and the longest is 19 days}}.',
                         ["lib:p1"])]),
        "holds more than a place"),
    "leftover_markup": (_report(claims=[("The lag is {{lib:p1 12.5 ± 3.1 Table 2}} days.", ["lib:p1"])]),
                        "markup the check reads as nothing"),
    "reserved_delimiter": (_report(claims=[('The lag is ⟦{{lib:p1 "12.5 ± 3.1 days" Table 2}}⟧.', ["lib:p1"])]),
                           "⟦ is drawn by the runtime"),
}


def _clause_count(function, marker: str) -> int:
    source = inspect.getsource(function)
    return source.count(marker) + source.count("return [\n") + source.count("return [NO_REPORT]")


def test_the_clause_keys_match_the_validators_source():
    """The librarian's report class runs its own jobs and the shared citation pass (``BINDING_CLAUSES``),
    as the configuration names them (row RC0); every refusal site in them has a key here."""
    from auto_research.agents.report_jobs import _jobs
    from auto_research.config_paths import load_orchestration_config
    from auto_research.provenance.bindings import check_bindings

    jobs = _jobs()
    names = load_orchestration_config()["report_jobs"]["literature_report"]
    assert set(names) == {"report_written", "librarian_support", "citations_resolve", "citations_evidence",
                          "citations_lineage", "librarian_rules"}, f"the librarian's class runs {names}: name each one's clauses"
    own = [jobs[n].check for n in names if not n.startswith("citations_")]
    assert sum(_clause_count(check, "problems.append(") for check in own) == len(LIBRARIAN_CLAUSES)
    assert inspect.getsource(check_bindings).count("result.add(") == len(BINDING_CLAUSES)
    assert _clause_count(jobs["citations_lineage"].check, "problems.append(") == len(LINEAGE_CLAUSES)


def test_every_clause_has_a_trigger_or_a_stated_reason_it_cannot_arise():
    for key in (*LIBRARIAN_CLAUSES, *LINEAGE_CLAUSES, *BINDING_CLAUSES):
        assert key in TRIGGERS or key in UNREACHABLE, (
            f"clause {key!r} has no trigger and no reason it is unreachable: add one here")
    assert not (set(TRIGGERS) & set(UNREACHABLE)), "a clause cannot be both triggered and unreachable"


@pytest.mark.parametrize("clause", sorted(TRIGGERS))
def test_turn_end_refuses_the_clause_naming_its_problem(tmp_path, clause):
    draft, needle = TRIGGERS[clause]
    p = _read_one(tmp_path)
    if clause == "unresolved":  # another role's receipt in the same store
        p.store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.xspec_utils.fit",
                     data="The fitted lag is 7.7 days.")
    if draft is not None:
        _run(p.execute("write_report", draft))
    outcome = _run(p.execute("turn_end", {"summary": "done"}))
    assert outcome.is_error and needle in outcome.text, (clause, outcome.text)


def test_the_two_legal_endings_are_accepted(tmp_path):
    p = _read_one(tmp_path)
    _run(p.execute("write_report", _report()))
    assert not _run(p.execute("turn_end", {"summary": "done"})).is_error
    q = _provider(tmp_path / "failed")
    _run(q.execute("write_report", {"content": "# summary\nNo source reachable.\n# status\nfailed\n"
                                                "# gaps\n- ADS 401\n"}))
    assert not _run(q.execute("turn_end", {"summary": "failed"})).is_error

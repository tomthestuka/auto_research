"""The invariant freeze (Phase 3 step 0): CLAUDE.md §9.3 as one deterministic suite over today's code.

``pytest tests/invariants`` is the parity oracle for Phase 3 steps 1-7. Every test drives a role
through ``tests/invariants/drivers.py``, the only role-aware code here, and asserts on what the run
records: the filed report, the exception raised, the ledger, the receipts. Every test runs on two
legs (``conftest.leg``, step 3): our own loop and a scripted agent runtime driven by production's
``SessionDriver`` through the real door; a clause genuinely the leg's own is a strict xfail there
(``conftest.LEG_SPECIFIC``).

Ruling-driven changes to frozen bodies (each names its ruling; assertions are never changed):

- 2026-11-23, row BR (user ruling 2026-11-04, CLAUDE.md §9.8: a brief is a report on its edge;
  main's rulings BR Q1/Q2): ``tool_request``, ``what_to_probe`` and ``follow_up`` left the result
  reports, so a turn writes each as its own report, ``write_report(report=<brief>)``. In
  ``test_receipts.py`` only the write steps of three bodies changed: ``_dispatch`` (the reviewer's
  report without ``# follow_up``, then its ``follow_up`` brief), the tool-request cell (the worker's
  report, then its ``tool_request`` brief, which carries the page number), the probe cell (the
  lead's rework report, then its ``what_to_probe`` brief). Every assertion is byte for byte as before
  (briefs are not minted, ruling BR Q1, so the receipt assertions hold unchanged). In the drivers,
  ``report_content("reviewer")`` now defaults to a report to the human: a one-write filing, which the
  reviewer cells of ``test_citation.py`` and ``test_receipts.py`` (channel, human reply) use; their
  clauses are reached on the same lookup and scope (the citation refusals and acceptances are
  ``check_report_fields`` over the reviewer's prose, now also its abstract, section and finding,
  which hold the same claim), and the human route adds only the parts-present check (met) and the
  render, which never refuses for a missing or failing LaTeX compiler (run with neither and with a
  failing one on PATH). ``Run.file_script("reviewer")`` keeps assigning the analysts and writes the
  ``follow_up`` brief; ``TurnResult.briefs`` holds what a turn filed beside its report. The drivers
  build the graph's state with production's ``graph.builder.review_update`` (the one routing rule of the
  reviewer's brief) and a revision's peers' requests through ``DebateToConverge.revision_task``.
"""

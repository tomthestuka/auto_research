"""Freeze of CLAUDE.md §9.3.3 (every number cited, a fixed evidence predicate) and §7's one citing
syntax, through each role's own loop (Phase 3 step 0, item I3).

Every cell scripts a turn of the real role (``drivers.Run.turn``) and judges what the model was
shown (the ``turn_end`` error result) and what the unit filed. A refusal cell carries its accepted
counterpart in the same run: the number written as its own citation of something the unit can cite.

Evidence reaches a seat the way production routes it: the worker runs a toolkit tool and the
librarian opens a paper in its own turn; the lead and the reviewer cite what ``handed=`` brings
(worker -> lead -> reviewer). The web network is faked beneath ``WebSource`` (outside the code under
test), as the driver does for every seat.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from unittest import mock

import pytest

from tests.invariants import drivers as d

NUMBER = "0.28"
"""A value the worker's toolkit tool returns (``ratio``) and the claims below state."""
REQUEST_NUMBER = "3.5"
NUMERIC_QUESTION = f"Estimate the {REQUEST_NUMBER} keV line ratio of the product."
PAGE_NUMBER = "7.5"


# ── script building ──────────────────────────────────────────────────────────────────────────


def _handle_of(sent: d.Sent, tool: str) -> str:
    """The receipt handle the result of the tool whose name ends with ``tool`` named."""
    for message in sent.messages:
        for result in getattr(message, "results", None) or ():
            if result.name.endswith(tool):
                return re.search(r"(?<![\w.-])([\w.-]+:[a-z]\d+)", result.content).group(1)
    raise LookupError(f"no result of {tool} on this call")


def _write(run: d.Run, role: str, claim):
    """The ``write_report`` call of ``role`` whose claim is ``claim`` (text, or a callable of what
    the call was sent); the librarian's finding names the paper it opened."""
    write, _, _ = d.report_tools(role)
    source = run.source(role)

    def item(sent: d.Sent):
        text = claim(sent) if callable(claim) else claim
        support = d.handles_shown(sent, source, "p")[-1:] if role == "librarian" else ()
        return write, {"content": d.report_content(role, claim=text, support=support)}

    return item


def _end(role: str):
    _, _, end = d.report_tools(role)
    return end, {"summary": "filed"}


async def _upstream(run: d.Run, role: str) -> tuple[list[d.TurnResult], str | None]:
    """The turns whose work reaches ``role`` and the handle of the worker's toolkit result in its
    scope: none for the seats that produce evidence themselves; the worker for the lead; the
    worker then the lead for the reviewer."""
    if role in ("worker", "librarian"):
        return [], None
    worker = await run.turn("worker", [*run.evidence_steps("worker"), *run.file_script("worker", claim=_ratio_of_worker)])
    assert worker.filed, [(r.name, r.text) for r in worker.tool_results]
    (handle,) = worker.handles("r")
    if role == "lead":
        return [worker], handle
    lead = await run.turn("lead", run.file_script("lead", claim=f"The band ratio is {{{{{handle}#/ratio}}}}."),
                          handed=[worker])
    assert lead.filed, [(r.name, r.text) for r in lead.tool_results]
    return [lead], handle


def _ratio_of_worker(sent: d.Sent) -> str:
    return f"The ratio is {{{{{_handle_of(sent, 'band_pa_summary')}#/ratio}}}}."


def _evidence(run: d.Run, role: str, upstream: str | None):
    """``(steps, cite)``: the script items through which ``role`` produces its own evidence and the
    claim stating :data:`NUMBER` as its own citation of what ``role`` can cite."""
    if role == "worker":
        return run.evidence_steps(role), _ratio_of_worker
    if role == "librarian":
        return run.evidence_steps(role), lambda sent: (
            f'The ratio is {{{{{_handle_of(sent, "read_paper")} "{NUMBER}" Table 2}}}}.')
    return [], f"The ratio is {{{{{upstream}#/ratio}}}}."


def _the_commit(run: d.Run):
    (commit,) = run.receipts.receipts(kind="commit")
    return commit


def _turn_ends(result: d.TurnResult, role: str):
    _, _, end = d.report_tools(role)
    return result.results_named(end)


def _filed_json(result: d.TurnResult) -> str:
    return result.report.model_dump_json()


# ── a number is its own citation ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("role", d.ROLES)
def test_a_typed_number_is_text_never_a_box(role, tmp_path):  # §9.3.3 every number cited; user ruling 2026-11-28
    """Value boxes (user ruling 2026-11-28, rewriting the cell "a typed number is refused"): a number
    typed outside a citation is text. The report files at its first turn_end, and a reader sees the
    typed number as written and only the cited value in a box the runtime drew."""
    async def go():
        async with d.open_run(tmp_path) as run:
            handed, upstream = await _upstream(run, role)
            steps, cite = _evidence(run, role, upstream)
            typed = f"The ratio is {NUMBER}."
            both = lambda sent: f"{typed} {cite(sent) if callable(cite) else cite}"  # noqa: E731
            return await run.turn(role, [*steps, _write(run, role, both), _end(role)], handed=handed), typed

    result, typed = asyncio.run(go())

    from auto_research.agents.roles import _for_reader

    (accepted,) = _turn_ends(result, role)
    assert not accepted.is_error, accepted.text
    assert result.error is None and result.filed
    assert typed in _filed_json(result) and "{{" in _filed_json(result)
    shown = json.dumps(_for_reader(result.report, result.receipts), ensure_ascii=False)
    # Each copy of the claim holds one box, the cited value's; the typed number stays text.
    assert typed in shown and shown.count("⟦") == shown.count("⟧") == shown.count(typed)
    assert len(re.findall(r'⟦(?:evidence 0\.280 |paper \\"0\.28\\" )', shown)) == shown.count(typed), shown
    if role in ("lead", "reviewer"):  # what the model was sent: the upstream report's value in its box
        assert "⟦evidence 0.280 " in result.sent[0].user_text() and "\\u27e6" not in result.sent[0].user_text()


# ── a harness return is navigation ───────────────────────────────────────────────────────────

async def _fetch(self, url, *, depth="advanced"):
    return f"# Page\nThe measured ratio is {PAGE_NUMBER} in this page.\n"


async def _search(self, query, *, limit=10):
    from auto_research.schemas import SearchResult

    return [SearchResult(source="web", title="A hit", url="https://example.org/a",
                         abstract=f"ratio {PAGE_NUMBER}")]


#: A text each harness return holds, quoted by the citation that rests on it; a kind absent here
#: (a listing the run does not control) is cited as a whole receipt.
_QUOTED = {"read_file": "400.0", "list_dir": "table_12345.csv", "web_fetch": PAGE_NUMBER,
           "web_search": PAGE_NUMBER}


@pytest.mark.parametrize("role", d.ROLES)
def test_a_harness_return_grounds_no_number(role, tmp_path):  # §9.3.3 every harness return is navigation
    from auto_research.sources import WebSource

    def resting_on_what_was_read(calls):
        def claim(sent: d.Sent) -> str:
            cites = []
            for call in calls:
                handle = _handle_of(sent, call.tool)
                cites.append(f'{call.kind} showed {{{{{handle} "{_QUOTED[call.kind]}"}}}}.'
                             if call.kind in _QUOTED else f"{call.kind} showed {{{{{handle}}}}}.")
            return " ".join(cites)
        return claim

    async def go():
        async with d.open_run(tmp_path) as run:
            calls = run.harness_calls(role)
            listing = next((c for c in calls if c.kind == "list_dir"), None)
            if listing is not None:  # a file the listing names, beside the product
                (Path(listing.arguments["path"]) / "table_12345.csv").write_text("x\n", encoding="utf-8")
            handed, upstream = await _upstream(run, role)
            steps, cite = _evidence(run, role, upstream)
            with mock.patch.object(WebSource, "fetch", _fetch), mock.patch.object(WebSource, "search", _search):
                result = await run.turn(
                    role, [*(call.step() for call in calls), *steps,
                           _write(run, role, resting_on_what_was_read(calls)), _end(role),
                           _write(run, role, cite), _end(role)],
                    handed=handed,
                )
            return result, calls, {call.kind: _handle_of(result.sent_after(call.tool), call.tool) for call in calls}

    result, calls, handles = asyncio.run(go())

    refused, accepted = _turn_ends(result, role)
    assert refused.is_error and not accepted.is_error and result.filed
    for call in calls:
        handle = handles[call.kind]
        assert f"cites {handle}, {call.named}: {d.NOT_EVIDENCE}" in refused.text, call.kind
    assert _QUOTED["web_fetch"] not in _filed_json(result)


def test_a_number_printed_by_the_shell_grounds_nothing(tmp_path):  # §9.3.3 the shell grounds nothing (§7 laundering)
    """``echo`` and ``python -c`` print the number the claim wants; the receipt of the shell's output
    is where the worker looked, and the same turn's accepted claim rests on its toolkit result."""

    async def go():
        async with d.open_run(tmp_path) as run:
            shell = run.harness_call("worker", "shell")
            result = await run.turn("worker", [
                shell.step(command=f"echo {NUMBER}"),
                shell.step(command=f"python -c 'print({NUMBER})'"),
                _write(run, "worker", lambda sent: " ".join(
                    f'{{{{{h} "{NUMBER}"}}}}' for h in d.handles_in(sent.results_text(), run.source("worker"), "r")[:2])),
                _end("worker"),
                *run.evidence_steps("worker"),
                _write(run, "worker", _ratio_of_worker), _end("worker"),
            ])
            return result, shell

    result, shell = asyncio.run(go())

    refused, accepted = _turn_ends(result, "worker")
    assert refused.is_error and not accepted.is_error and result.filed
    first, second = d.handles_in(result.sent_after(shell.tool, 1).results_text(), result.source, "r")[:2]
    assert f"cites {first}, {shell.named}: {d.NOT_EVIDENCE}" in refused.text
    assert f"cites {second}, {shell.named}" in refused.text
    assert first not in _filed_json(result) and second not in _filed_json(result)


@pytest.mark.parametrize("role", ["worker", "lead", "reviewer"])
def test_a_locator_on_a_toolkit_result_is_refused(role, tmp_path):  # §9.3.3 only a paper takes a locator
    async def go():
        async with d.open_run(tmp_path) as run:
            handed, upstream = await _upstream(run, role)
            steps, cite = _evidence(run, role, upstream)
            handle = (lambda sent: _handle_of(sent, "band_pa_summary")) if role == "worker" else (lambda sent: upstream)
            located = lambda sent: f'The ratio is {{{{{handle(sent)} "{NUMBER}" Table 2}}}}.'  # noqa: E731
            return await run.turn(role, [*steps, _write(run, role, located), _end(role),
                                         _write(run, role, cite), _end(role)], handed=handed)

    result = asyncio.run(go())

    refused, accepted = _turn_ends(result, role)
    assert refused.is_error and d.LOCATOR_NOT_PAPER in refused.text
    assert not accepted.is_error and result.filed and "Table 2" not in _filed_json(result)


def test_a_catalog_listing_grounds_nothing():  # §9.3.3 a catalog listing is navigation
    pytest.skip("needs driver: the lead's catalog_query exists only on a run with a declared store "
                "(open_run drops the fixture's store tools, drivers._drop_store_tools), and no "
                "open_run option keeps one")


def test_a_toolkit_receipt_without_a_recorded_commit_grounds_nothing(tmp_path):  # §9.3.3 a registered toolkit at a recorded commit
    """The worker's own result is evidence for the worker (and its citation is accepted); the same
    producer stamped with no toolkit commit is not. A reviewer's citation of a handed worker result
    (``test_a_typed_number_is_refused_and_its_citation_accepted``) rests on the first kind."""

    async def go():
        async with d.open_run(tmp_path) as run:
            worker = await run.turn("worker", [*run.evidence_steps("worker"),
                                               *run.file_script("worker", claim=_ratio_of_worker)])
            assert worker.filed
            (handle,) = worker.handles("r")
            real = run.receipts.get(handle)
            unrecorded = run.receipts.mint(source=worker.source, kind="result", produced_by=real.produced_by,
                                           data="ratio: 0.28\n", toolkit_commit=None)
            return real, unrecorded, worker.unit

    real, unrecorded, unit = asyncio.run(go())

    assert real.toolkit_commit and d.is_evidence(real, unit)
    assert not d.is_evidence(unrecorded, unit)


# ── a receipt outside the unit's scope ───────────────────────────────────────────────────────


@pytest.mark.parametrize("role", d.ROLES)
def test_a_receipt_the_unit_was_never_handed_grounds_nothing(role, tmp_path):  # §9.3.3 scope of citation
    """The peer's receipt exists in the run (a ``view_receipt`` opens it); citing it is scoped out. The
    peer is a unit that is not the citer's child (step 6a row S: a child's report reaches its parent, which
    may then cite what it cites), so the lead, the working analysts' parent, cites a librarian's paper."""

    async def go():
        async with d.open_run(tmp_path) as run:
            if role in ("worker", "lead"):  # a literature seat's paper
                peer = await run.turn("librarian", run.file_script("librarian"))
                foreign = f'{{{{{peer.handles("p")[0]} "4.0" Table 2}}}}'
            else:  # the worker's toolkit result
                peer = await run.turn("worker", [*run.evidence_steps("worker"),
                                                 *run.file_script("worker", claim=_ratio_of_worker)])
                foreign = f"{{{{{peer.handles('r')[0]}#/ratio}}}}"
            assert peer.filed
            steps, cite = _evidence(run, role, None)
            plain = d.CLAIM
            result = await run.turn(role, [
                *steps, _write(run, role, f"The ratio is {foreign}."), _end(role),
                _write(run, role, cite if steps else plain), _end(role),
            ])
            return result, foreign

    result, foreign = asyncio.run(go())

    refused, accepted = _turn_ends(result, role)
    handle = re.search(r"\{\{([^\s#}]+)", foreign).group(1)
    assert refused.is_error and f"cites {handle}, {d.NOT_CITABLE}" in refused.text
    assert not accepted.is_error and result.filed and handle not in _filed_json(result)


# ── a paper value is attributed with a locator ───────────────────────────────────────────────


@pytest.mark.parametrize("role", ["librarian", "reviewer"])
def test_a_paper_value_needs_attribution_with_a_locator(role, tmp_path):  # §9.3.3 a paper, by attribution with a locator
    async def go():
        async with d.open_run(tmp_path) as run:
            opened = run.evidence_steps("librarian")
            attributed = lambda sent: (  # noqa: E731
                f'The paper reports {{{{{_handle_of(sent, "read_paper")} "4.0" Table 2}}}}.')
            if role == "librarian":
                handed, steps, handle = [], opened, lambda sent: _handle_of(sent, "read_paper")
            else:
                paper = await run.turn("librarian", [*opened, *run.file_script("librarian", claim=attributed)[len(opened):]])
                assert paper.filed, [(r.name, r.text) for r in paper.tool_results]
                handed, steps, handle = [paper], [], lambda sent: paper.handles("p")[0]
            no_place = lambda sent: f'The paper reports {{{{{handle(sent)} "4.0"}}}}.'  # noqa: E731
            good = lambda sent: f'The paper reports {{{{{handle(sent)} "4.0" Table 2}}}}.'  # noqa: E731
            return await run.turn(role, [
                *steps, _write(run, role, no_place), _end(role), _write(run, role, good), _end(role),
            ], handed=handed)

    result = asyncio.run(go())

    unplaced, accepted = _turn_ends(result, role)
    assert unplaced.is_error and d.PAPER_UNPLACED in unplaced.text
    assert not accepted.is_error and result.filed and "Table 2" in _filed_json(result)


# ── the request is cite-only ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("role", d.ROLES)
def test_the_requests_number_grounds_only_where_the_request_is_cited(role, tmp_path):  # §9.3.3 the task, cite-only
    """Production order: the reviewer's turn mints the request's receipt first and its brief reaches
    the unit. The number is quoted from the request (a typed one is text since 2026-11-28); a citation
    of the task brief (not evidence) is refused."""

    async def go():
        async with d.open_run(tmp_path) as run:
            handed = []
            if role != "reviewer":
                first = await run.turn("reviewer", run.file_script("reviewer"), question=NUMERIC_QUESTION)
                assert first.filed
                handed = [first]
            from auto_research.provenance.store import INPUT_SOURCE, REQUEST_PRODUCER

            def request_handle() -> str:
                (handle,) = [r.handle for r in run.receipts.receipts(source=INPUT_SOURCE)
                             if r.produced_by == REQUEST_PRODUCER]
                return handle

            def brief_handle() -> str | None:
                """The task brief's receipt (the librarian's turn mints none)."""
                return next((r.handle for r in run.receipts.receipts(source=INPUT_SOURCE)
                             if r.produced_by != REQUEST_PRODUCER), None)

            quote = lambda h: f'The line is at {{{{{h} "{REQUEST_NUMBER} keV"}}}}.'  # noqa: E731
            steps, _ = _evidence(run, role, None)
            if role == "reviewer":
                script = [_write(run, role, lambda sent: quote(request_handle())), _end(role)]
                return await run.turn(role, script, question=NUMERIC_QUESTION), None
            # The brief the unit is handed is minted when its turn starts: a first, failing pass names it.
            on_brief = [] if role == "librarian" else [
                _write(run, role, lambda sent: quote(brief_handle())), _end(role)]
            result = await run.turn(role, [
                *steps, *on_brief,
                _write(run, role, lambda sent: quote(request_handle())), _end(role),
            ], handed=handed, question=NUMERIC_QUESTION)
            return result, (request_handle(), brief_handle())

    result, handles = asyncio.run(go())

    ends = _turn_ends(result, role)
    assert result.filed and not ends[-1].is_error
    if role == "reviewer":
        assert len(ends) == 1 and "input:h" in _filed_json(result)
    else:
        request, brief = handles
        assert request != brief
        if brief is not None and role != "librarian":
            assert ends[0].is_error and f"cites {brief}" in ends[0].text and d.NOT_EVIDENCE in ends[0].text
            assert brief not in _filed_json(result)
        assert request in _filed_json(result)


# ── the coding pipeline's commit ─────────────────────────────────────────────────────────────


def test_a_commit_receipt_grounds_a_number(tmp_path):  # §9.3.3 a coding-pipeline commit
    """The lead's chain commits; the ``commit`` receipt's record holds the submissions used, which
    stands as its own citation."""

    async def go():
        async with d.open_run(tmp_path, pipeline=True, config={"tool_author_submit_cap": 1}) as run:
            worker = await run.turn("worker", run.file_script("worker", tool_request=d.NEW_TOOL))
            cited = lambda sent: (  # noqa: E731
                f"The tool was committed after {{{{{_the_commit(run).handle}#/submissions_used}}}} submission.")
            return await run.turn(
                "lead", [d.brief_step(), d.submit_step(), _write(run, "lead", cited), _end("lead")],
                handed=[worker], coder=[d.coder_edit(passing=True)], colead=d.review_script(approved=True),
                compactor=["The coder added the tool and its test."],
            )

    result = asyncio.run(go())

    (commit,) = result.receipts.receipts(kind="commit")
    assert d.is_evidence(commit, result.unit) and commit.source == result.source
    (accepted,) = _turn_ends(result, "lead")
    assert not accepted.is_error and result.filed
    assert f"{commit.handle}#/submissions_used" in _filed_json(result)


# ── evidence starts from the store (the lineage job, value boxes row 6) ──────────────────────


def _unread(run: d.Run):
    """The worker's data tool on the product alone: it reads no stored object, so what it returns is
    evidence whose chain reaches no store object."""
    product = str(run.product)
    return lambda sent: (d.tool_named(sent, "band_pa_summary"), {"csv_path": product})


def _latest_ratio(run: d.Run):
    """A claim stating the ratio of the worker's latest toolkit result in this turn."""
    source = run.source("worker")
    return lambda sent: f"The ratio is {{{{{d.handles_shown(sent, source, 'r')[-1]}#/ratio}}}}."


async def _both_results(run: d.Run) -> tuple[d.TurnResult, str, str]:
    """A worker turn that runs the data tool without and with the stored object, files the second
    result's ratio and names the first as a whole receipt (no value, so no lineage): both reach the
    reports it hands on. Returns the turn and the two handles (unread, read)."""
    source = run.source("worker")

    def claim(sent: d.Sent) -> str:
        unread, read = d.handles_shown(sent, source, "r")[:2]
        return f"The ratio is {{{{{read}#/ratio}}}}; a summary of the product alone is {{{{{unread}}}}}."

    worker = await run.turn("worker", [_unread(run), *run.evidence_steps("worker"),
                                       *run.file_script("worker", claim=claim)])
    assert worker.filed, [(r.name, r.text) for r in worker.tool_results]
    unread, read = worker.handles("r")
    return worker, unread, read


def _assert_lineage(refused, accepted, result: d.TurnResult, unread: str, read: str, label: str = "result") -> None:
    assert refused.is_error and f"{label} · evidence:" in refused.text and d.NO_STORE_END in refused.text
    assert f"{{{{{unread}#/ratio}}}} is evidence from band_pa_summary" in refused.text
    assert read not in refused.text, "a value whose chain reaches the store is not named"
    assert not accepted.is_error and result.filed
    assert f"{read}#/ratio" in _filed_json(result) and f"{unread}#/ratio" not in _filed_json(result)


def test_a_worker_value_whose_chain_reaches_no_store_object_is_refused(tmp_path):  # lineage: worker
    async def go():
        async with d.open_run(tmp_path) as run:
            return await run.turn("worker", [
                _unread(run), _write(run, "worker", _latest_ratio(run)), _end("worker"),
                *run.evidence_steps("worker"), _write(run, "worker", _latest_ratio(run)), _end("worker"),
            ])

    result = asyncio.run(go())

    unread, read = result.handles("r")
    refused, accepted = _turn_ends(result, "worker")
    _assert_lineage(refused, accepted, result, unread, read)


@pytest.mark.parametrize("role", ["lead", "reviewer"])
def test_a_received_value_whose_chain_reaches_no_store_object_is_refused(role, tmp_path):  # lineage: lead, reviewer
    """A value a received report hands on is walked over the run's whole store (view is global): the
    worker's unread result, in the unit's scope through the worker's report (and the lead's, for the
    reviewer), is refused; the worker's result that read the stored object is accepted."""

    async def go():
        async with d.open_run(tmp_path) as run:
            worker, unread, read = await _both_results(run)
            handed = [worker]
            if role == "reviewer":
                lead = await run.turn("lead", run.file_script(
                    "lead", claim=f"The ratio is {{{{{read}#/ratio}}}}; the product alone gives {{{{{unread}}}}}."),
                    handed=[worker])
                assert lead.filed, [(r.name, r.text) for r in lead.tool_results]
                handed = [lead]
            result = await run.turn(role, [
                _write(run, role, f"The ratio is {{{{{unread}#/ratio}}}}."), _end(role),
                _write(run, role, f"The ratio is {{{{{read}#/ratio}}}}."), _end(role),
            ], handed=handed)
            return result, unread, read

    result, unread, read = asyncio.run(go())

    refused, accepted = _turn_ends(result, role)
    _assert_lineage(refused, accepted, result, unread, read)


def test_an_answer_value_whose_chain_reaches_no_store_object_is_refused(tmp_path):  # lineage: answer
    """A job's answer (row RC2) holds the lineage job too: the worker asked a job answers with its
    unread result, is refused under ``answer · evidence``, and answers with the result that read the
    stored object."""
    answer = lambda claim: lambda sent: ("write_report", {  # noqa: E731
        "content": f"# status\nsucceeded\n# answer\n{claim(sent)}\n"})

    async def go():
        async with d.open_run(tmp_path) as run:
            ratio = _latest_ratio(run)
            run.models["worker"].load([
                _unread(run), answer(ratio), ("turn_end", {"summary": "answered"}),
                *run.evidence_steps("worker"), answer(ratio), ("turn_end", {"summary": "answered"}),
            ])
            reviewer = run.unit("reviewer")
            asked = await run.spawner.ask(reviewer, run.unit("worker"),
                                          "# question\nWhat band ratio does the product give?\n"
                                          "# wanted\nThe ratio, a number with its receipt.\n",
                                          call="c9_0", peers=run.router.directory(reviewer))
            assert not asked.is_error, asked.text
            job = run.spawner.jobs[f"{reviewer}/c9_0"]
            await asyncio.wait_for(asyncio.shield(job.task), timeout=120)
            sent = run.models["worker"].sent
            answers = [e.text for e in run.control.peek_inbox(reviewer) if e.kind == "answer"]
            return job, sent, d.handles_shown(sent[-1], run.source("worker"), "r"), answers

    job, sent, (unread, read), answers = asyncio.run(go())

    refused = sent[3].results_text()  # what the call after the first turn_end was shown
    assert "answer · evidence:" in refused and d.NO_STORE_END in refused
    assert f"{{{{{unread}#/ratio}}}} is evidence from band_pa_summary" in refused
    assert job.status == "answered", sent[-1].results_text()[-1500:]
    (shown,) = answers
    assert f"{read}#/ratio" in shown and f"{unread}#/ratio" not in shown

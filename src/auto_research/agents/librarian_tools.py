"""The librarian's tools: search, read in full, write the report, end the turn.

The librarian is one ReAct loop that ends only through ``turn_end``: the same shape as every other
graph role. This provider is its whole tool surface:

- ``search_literature`` — one query against one source; hits come back numbered and are **leads,
  not evidence**: an abstract teaser is never what a finding rests on.
- ``read_paper`` — fetch a hit's PDF (or open a knowledge-base paper) and attach it to the model's
  context, where every vendor reads it natively and it stays for the rest of the loop. The open
  mints a paper receipt in the run's store (:mod:`auto_research.sources.receipts`) that cites the
  PDF itself and assigns the handle (``lib:p1``, ``lib:p2`` …). A paper is cited, never text-matched.
- ``web_fetch`` — the same for a web page (``lib:w1`` …).
- ``text_search`` — search the local knowledge base of papers earlier runs already read.
- its execution backend's tools (``extra_tools``: the shell, the environment tools and its
  toolkit's tools, from the unit's ``SandboxToolProvider``), so it checks what data exists and
  real data against the literature (user rulings 2026-12-04 1, Q5).
- ``write_report`` / ``edit_report`` — write and edit the ``LiteratureReport`` draft document.
- ``turn_end`` — submit it; the validator rejects with a reason and the loop continues.

The last three are the guard's report tool set (``guard.report``), composed beside this provider's
own tools; they run this provider's editor (``_edit_report``), validator (``turn_problems``) and
lock (``_lock``).

The model never names a file it writes and never types a reference: the report cites handles,
the handles resolve to receipts this loop minted, and ``turn_end`` runs the shared binding check
(:func:`auto_research.provenance.check_bindings`) over every prose field.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from auto_research.agents.react import (
    EMPTY_SUMMARY,
    EDIT_REPORT_TOOL,
    ExtraTool,
    ToolOutcome,
    _run_extra_tool,
    report_shape_notes,
)
from auto_research.agents.report_edit import (
    LIBRARIAN_BLOCKS,
    change,
    edit_tool_def,
    outline,
    render,
    reply_lines,
    write_tool_def,
)
from auto_research.provenance import ReceiptStore, ScopedLookup, check_bindings, paper_attributions
from auto_research.schemas.artifacts import Receipt
from auto_research.agents.paper_tools import READ_PAPER_TOOL, PaperReader, format_ids
from auto_research.schemas.artifacts import PaperAttribution
from auto_research.schemas.literature import LiteratureReport
from auto_research.schemas.search import SearchResult
from auto_research.guard.inputs import Scope
from auto_research.guard.receipts import mint_page
from auto_research.sources.receipts import mint_paper_receipt

SEARCH_LITERATURE_TOOL = "search_literature"
WEB_FETCH_TOOL = "web_fetch"
TEXT_SEARCH_TOOL = "text_search"


#: The librarian's receipt source: its papers and pages are ``lib:pN`` / ``lib:wN``.
LIBRARIAN_SOURCE = "lib"

#: Characters of a web page shown per read. A page ends at a line break, so a number is never cut
#: in two across pages; the quote check runs against the whole text regardless.
READ_WINDOW_CHARS = 24_000

#: The identifier keys a search result carries, mapped to a receipt's persistent-id keys.
_ID_KEYS = {"bibcode": "bibcode", "arxiv_id": "arxiv", "doi": "doi"}

Recorder = Callable[..., Awaitable[None]]


class LibrarianToolProvider:
    """Tool surface for one librarian loop, and the catalog of what that loop has read.

    ``captures`` maps each handle this loop opened to its receipt; it is the only thing a report may
    cite, and what the reviewer receives beside the report. The receipts themselves live in the
    run's shared ``store``. ``hits`` are the numbered search results the model reads from.
    ``paper_ids`` links a paper receipt to its knowledge-base row, so the report's findings can be
    laid down as memory on the papers they cite.
    """

    def __init__(
        self,
        sources: Mapping[str, Any],
        *,
        storage: Any,
        store: ReceiptStore,
        report_path: Path,
        papers_dir: Path,
        web_source: Any | None = None,
        retrieval: Any | None = None,
        source_key: str = LIBRARIAN_SOURCE,
        record: Recorder | None = None,
        downloader: Callable[[str, Path], Path | None] | None = None,
        paper_minter: Callable[..., Receipt | None] | None = None,
        extra_tools: Sequence[ExtraTool] = (),
    ) -> None:
        self.sources = dict(sources)
        # The unit's execution backend's tools (its shell, environment and toolkit tools), declared
        # before its own so the report tools follow its own (``guard.report``), each run by the
        # backend's provider, which validates, brackets and receipts it under the unit's source.
        self.extra_tools = extra_tools  # iterated at each reading (a live view is read again)
        self.storage = storage
        self.store = store
        self.report_path = report_path
        self.papers_dir = papers_dir
        self.web_source = web_source if web_source is not None else self.sources.get("web")
        self.retrieval = retrieval
        self.source_key = source_key
        self._record_event = record
        if downloader is None:
            from auto_research.sources.downloads import download_pdf

            downloader = download_pdf
        self._download = downloader
        # What this librarian may cite: its own receipts, plus papers another role receipted first
        # and the reader admitted by reuse. Never a receipt from elsewhere in the run.
        self.scope = ScopedLookup(store, own_source=source_key)
        # The shared paper reader (agents/paper_tools.py): native PDF, one receipt per paper for the
        # whole run, admitted into this scope.
        self.reader = PaperReader(
            store, self.scope, source=source_key, storage=storage,
            minter=paper_minter or mint_paper_receipt,
            unreadable_action="record it among the report's gaps",
        )
        self.hits: list[SearchResult] = []
        self.captures: dict[str, Receipt] = {}
        self.paper_ids: dict[str, int] = {}
        self.written_report: LiteratureReport | None = None

    # ------------------------------------------------------------------ definitions

    def tool_definitions(self) -> list[dict]:
        return [
            *(definition for definition, _ in self.extra_tools),
            {
                "name": SEARCH_LITERATURE_TOOL,
                "description": (
                    "Search one literature source and get back numbered hits (title, year, "
                    "identifiers, whether a PDF is available, an abstract teaser). Hits are leads "
                    "for what to read: open one with read_paper(hit=N) before you rely on it. "
                    "Sources: " + ", ".join(self.sources) + "."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "source": {
                            "type": "string",
                            "enum": list(self.sources),
                            "description": "The source to query.",
                        },
                        "query": {
                            "type": "string",
                            "description": (
                                "A short keyword query of 3–6 distinctive terms. arXiv returns "
                                "papers matching all of them when any do. Each source also takes "
                                "its own field syntax, to find a known paper: arXiv "
                                "'au:Smith AND abs:\"quasar lag\"'; NASA ADS "
                                "'author:\"Smith\" year:2021 abs:\"quasar lag\"'."
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum number of hits (default 10).",
                        },
                    },
                    "required": ["source", "query"],
                },
            },
            PaperReader.definition(
                extra_properties={"hit": {"type": "integer", "description": "A search hit number."}},
                lead="Open a search hit with hit=N (its PDF is downloaded). ",
            ),
            {
                "name": WEB_FETCH_TOOL,
                "description": (
                    "Read one web page's full text, one page at a time: pass url to open it, or "
                    "handle='lib:wK' with the offset the previous page named to continue. The "
                    "first open assigns the page its handle; list it in a finding's support for "
                    "what the page says in words — a method, a convention, a tool's behaviour, a "
                    "known issue. A value on a page points to the paper that published it: open "
                    "that paper and attribute the value there. Use it for documentation, code, "
                    "data-product notes, discussions, and a paper whose PDF is not downloadable."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "The page to open."},
                        "handle": {"type": "string", "description": "A page you already opened."},
                        "offset": {
                            "type": "integer",
                            "description": "Character offset to read from (default 0).",
                        },
                    },
                },
            },
            text_search_definition(),
            # write_report, edit_report and turn_end follow: the guard's report tool set, serving
            # this provider's own editor, validator and lock (`guard.report.compose`), B1.
        ]

    # ------------------------------------------------------------------ dispatch

    async def execute(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        if name == SEARCH_LITERATURE_TOOL:
            return await self._search(arguments)
        if name == READ_PAPER_TOOL:
            return await self._read_paper(arguments)
        if name == WEB_FETCH_TOOL:
            return await self._web_fetch(arguments)
        if name == TEXT_SEARCH_TOOL:
            return await self._text_search(arguments)
        extra = await _run_extra_tool(self.extra_tools, name, arguments)
        if extra is not None:
            return extra
        return ToolOutcome(text=f"unknown tool: {name}", is_error=True)

    # ------------------------------------------------------------------ search

    async def _search(self, arguments: Mapping[str, Any]) -> ToolOutcome:
        source_name = str(arguments.get("source", ""))
        source = self.sources.get(source_name)
        if source is None:
            return ToolOutcome(text=f"unknown source: {source_name}", is_error=True)
        query = str(arguments.get("query", ""))
        limit = _int(arguments.get("limit"), 10)
        match = None
        try:
            if hasattr(source, "search_with_match"):
                results, match = await source.search_with_match(query, limit=limit)
            else:
                results = await source.search(query, limit=limit)
        except Exception as exc:  # noqa: BLE001 — one source failing is a note, never a dead loop
            # [I9]: a failing source is recorded, not swallowed, so a spent key or quota shows up
            # in the run record instead of silently zeroing that source.
            await self._record(
                "librarian.source.error", level=3,
                summary=f"source '{source_name}' failed",
                data={"source": source_name, "query": query, "error": repr(exc)},
            )
            return ToolOutcome(
                text=f"source '{source_name}' failed: {type(exc).__name__}: {exc}", is_error=True
            )
        if not results:
            return ToolOutcome(text="(no results)")
        lines = []
        if match == "any":
            lines.append(
                "(No paper matched all of your terms; these match some of them. Use fewer, more "
                "distinctive terms, or field syntax, for a tighter match.)"
            )
        for result in results:
            self.hits.append(result)
            lines.append(_hit_line(len(self.hits), result))
        return ToolOutcome(text="\n".join(lines))

    async def _text_search(self, arguments: Mapping[str, Any]) -> ToolOutcome:
        return await run_text_search(self.retrieval, self.storage, arguments)

    # ------------------------------------------------------------------ reading

    async def _read_paper(self, arguments: Mapping[str, Any]) -> ToolOutcome:
        """``hit=N`` downloads a search hit; ``path=``/``handle=`` are the shared reader's own."""
        if arguments.get("hit") is None:
            if arguments.get("handle"):
                outcome, receipt = self.reader.open_handle(str(arguments["handle"]).strip())
            elif arguments.get("path"):
                pdf = Path(str(arguments["path"])).expanduser()
                # A paper receipt is evidence: only a PDF in the papers folder (where downloads land,
                # outside every role's write reach) becomes one, never a file a run wrote.
                if not pdf.resolve().is_relative_to(Path(self.papers_dir).resolve()):
                    return ToolOutcome(text=f"read_paper: open papers by hit= or handle=; {pdf} is not in the "
                                            "papers folder.", is_error=True)
                if not pdf.is_file():
                    return ToolOutcome(text=f"read_paper: {pdf} is not a file.", is_error=True)
                outcome, receipt = await self.reader.open_pdf(pdf)
                if receipt is not None and receipt.handle not in self.paper_ids:
                    await self._store_paper(receipt.handle, pdf, None)
            else:
                return ToolOutcome(text="read_paper: pass hit=N, path=... or handle=....", is_error=True)
            return self._opened(outcome, receipt)

        number = _int(arguments.get("hit"), 0)
        if not 1 <= number <= len(self.hits):
            return ToolOutcome(
                text=f"read_paper: no hit {number} (hits so far: 1–{len(self.hits)}).", is_error=True
            )
        result = self.hits[number - 1]
        pdf = await asyncio.to_thread(self._fetch_pdf, result)
        if pdf is None:
            return ToolOutcome(
                text=(
                    f"read_paper: no downloadable PDF for hit {number} ({result.title}). "
                    + (f"Try web_fetch on {result.url}, or " if result.url else "")
                    + "record it among the report's gaps."
                ),
                is_error=True,
            )
        outcome, receipt = await self.reader.open_pdf(pdf, title=result.title, ids=_ids_of(result))
        if receipt is not None and receipt.handle not in self.paper_ids:
            await self._store_paper(receipt.handle, pdf, result)
        return self._opened(outcome, receipt)

    def _opened(self, outcome: ToolOutcome, receipt: Receipt | None) -> ToolOutcome:
        if receipt is not None:
            self.captures.setdefault(receipt.handle, receipt)
        return outcome

    async def _web_fetch(self, arguments: Mapping[str, Any]) -> ToolOutcome:
        offset = _int(arguments.get("offset"), 0)
        handle = str(arguments.get("handle") or "").strip()
        if handle:
            receipt = self.captures.get(handle)
            if receipt is None or receipt.kind != "web":
                return ToolOutcome(text=f"web_fetch: no page opened as '{handle}'.", is_error=True)
            return ToolOutcome(text=self._page(receipt, offset, WEB_FETCH_TOOL))
        url = str(arguments.get("url") or "").strip()
        if not url:
            return ToolOutcome(text="web_fetch: pass url=... or handle='lib:wK'.", is_error=True)
        if self.web_source is None or not hasattr(self.web_source, "fetch"):
            return ToolOutcome(text="web_fetch is not available in this run.", is_error=True)
        try:
            text = await self.web_source.fetch(url)
        except Exception as exc:  # noqa: BLE001 — a page that will not load is a note
            await self._record(
                "librarian.web_fetch.error", level=3, summary=f"fetch failed: {url[:80]}",
                data={"url": url, "error": repr(exc)},
            )
            return ToolOutcome(text=f"web_fetch failed for {url}: {exc}", is_error=True)
        if not text.strip():
            return ToolOutcome(text=f"web_fetch: {url} returned no text.", is_error=True)
        # The page's `web` receipt, minted by the guard (`guard.receipts.mint_page`); its stored
        # text is what this loop pages through and quotes are checked against.
        receipt = await mint_page(Scope(store=self.store, source=self.source_key), url, text)
        self.captures.setdefault(receipt.handle, receipt)
        return ToolOutcome(text=self._page(receipt, offset, WEB_FETCH_TOOL))

    def _fetch_pdf(self, result: SearchResult) -> Path | None:
        """Download the result's PDF, trying its PDF link first and then its full-text links."""
        from auto_research.storage.database import safe_filename

        source_id = next(
            (result.identifiers[k] for k in ("arxiv_id", "bibcode", "doi") if result.identifiers.get(k)),
            result.title,
        )
        destination = self.papers_dir / safe_filename(f"{result.source}_{source_id}")
        if destination.is_file():
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        urls = [str(result.pdf_url)] if result.pdf_url else []
        urls += [str(link.url) for link in result.full_text_links if str(link.url) not in urls]
        for url in urls:
            path = self._download(url, destination)
            if path is not None:
                return path
        return None

    async def _store_paper(self, handle: str, pdf: Path, result: SearchResult | None) -> None:
        """Lay the paper down in the knowledge base so later runs can find it."""
        from auto_research.storage.database import paper_from_local_file, paper_from_search_result

        try:
            record = (
                paper_from_search_result(result, pdf)
                if result is not None
                else paper_from_local_file(pdf)
            )
            self.paper_ids[handle] = await self.storage.upsert_paper(record)
        except Exception as exc:  # noqa: BLE001 — the knowledge base is a convenience, not the record
            await self._record(
                "librarian.store_paper.error", level=3, summary=f"could not store {handle}",
                data={"handle": handle, "error": repr(exc)},
            )

    # ------------------------------------------------------------------ report

    def _lock(self) -> None:
        """``turn_end`` accepted: the pass's report is locked (ruling Q3, every unit)."""
        self._locked = True

    def _edit_report(self, arguments: Mapping[str, Any], tool: str = EDIT_REPORT_TOOL) -> ToolOutcome:
        """Apply one edit_report (Edit) or write_report (Write) to the draft document (A7).

        Only what the librarian writes; `attributed_values` is the runtime's, set at filing.
        """
        if getattr(self, "_locked", False):
            return ToolOutcome(
                text=f"{tool}: your report is filed and locked by turn_end; it stands as filed.",
                is_error=True,
            )
        result = change(self._values(self.written_report), LIBRARIAN_BLOCKS, tool, arguments)
        problems = list(result.problems)
        report = None
        if not problems:
            try:
                report = LiteratureReport.model_validate(result.values)
            except ValidationError as exc:
                problems.append(f"the draft does not validate: {exc}")
        if problems:
            from auto_research.guard.jobs import RESULT, Problem, grouped

            return ToolOutcome(
                text=(
                    f"{tool}: nothing changed.\n"
                    + "\n".join(grouped([Problem(RESULT, "parse", p) for p in problems]))
                    + "\n" + self._outline(self.written_report)
                    + "\nThe draft on file reads:\n"
                    + render(self._values(self.written_report), LIBRARIAN_BLOCKS).rstrip("\n")
                ),
                is_error=True,
            )
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        self.report_path.write_text(report.model_dump_json() + "\n", encoding="utf-8")
        self.written_report = report
        lines = reply_lines(tool, result, render(self._values(report), LIBRARIAN_BLOCKS))
        lines.append(self._outline(report))
        lines.extend(self._shape_notes(report))
        # The jobs turn_end runs on what the report cites (resolve, evidence), as a note now (row RC0).
        from auto_research.agents.report_jobs import preview_problems
        from auto_research.guard.jobs import RESULT, grouped

        ahead = preview_problems("literature_report", RESULT, report, self)
        if ahead:
            lines.append("turn_end will refuse until these are fixed:")
            lines.extend(grouped(ahead))
        return ToolOutcome(text="\n".join(lines))

    @staticmethod
    def _values(report: LiteratureReport | None) -> dict[str, Any]:
        if report is None:
            return {}
        dumped = report.model_dump(mode="json")
        return {
            b.field: dumped.get(b.field) if b.field in report.model_fields_set else None
            for b in LIBRARIAN_BLOCKS
        }

    @classmethod
    def _outline(cls, report: LiteratureReport | None) -> str:
        return outline(cls._values(report), LIBRARIAN_BLOCKS, {"status": "reads as 'failed'"})

    @staticmethod
    def _shape_notes(report: LiteratureReport) -> list[str]:
        succeeded = report.status == "succeeded"
        return report_shape_notes(
            report.summary, report.findings, findings_required=succeeded,
            carries_results=succeeded, cite="naming in support the documents behind it",
        )

    def _warnings(self) -> list[str]:
        """The warnings turn_end adds; it files the report anyway (ruling 2026-10-18)."""
        if self.written_report is None:
            return []
        return [n for n in self._shape_notes(self.written_report) if n.startswith("Warning:")]

    def _opened_text(self) -> str:
        """The handles this pass can cite (B18: named where they are needed, review_report gone)."""
        if not self.captures:
            return "You have opened no document in this pass yet."
        return "The documents you opened in this pass: " + ", ".join(self.captures) + "."

    def turn_problems(self) -> list[str]:
        """This librarian's report as its ``turn_end`` judges it (its class's jobs), texts."""
        from auto_research.agents.report_jobs import turn_reports
        from auto_research.guard.jobs import UnitTurn, run

        turn = UnitTurn(report=self)
        return [p.text for p in run(turn_reports("literature_report", turn), "turn_end", turn)]

    def citations(self, report: LiteratureReport) -> Any:
        """The shared citation pass over every prose field (P0/P2; ``provenance.BindingResult``, its
        problems tagged ``resolve`` or ``evidence``, row RC0).

        Every handle must resolve in this librarian's scope and its bytes must still match. A paper
        is cited, never text-matched (human ruling 2026-09-24), so a value taken from a paper is
        written as an **attribution** with its place (``{{lib:p3 "12.5 ± 3.1 days" Table 2}}``),
        unverified here and collected for a person to check (:meth:`attributed_values`). A number
        typed outside a citation is text (2026-11-28, value boxes); every citation is checked, the
        gaps' too.
        """
        from auto_research.provenance.bindings import BindingResult

        result = BindingResult()

        def merge(part: Any) -> None:
            result.problems.extend(part.problems)
            result.jobs.extend(part.jobs)
            result.bindings.extend(part.bindings)

        for n, finding in enumerate(report.findings, 1):
            merge(check_bindings(finding.claim, self.scope, own_source=self.source_key, label=f"Finding {n}"))
        merge(check_bindings(report.summary, self.scope, own_source=self.source_key, label="The summary"))
        for n, gap in enumerate(report.gaps, 1):
            merge(check_bindings(gap, self.scope, own_source=self.source_key, label=f"Gap {n}"))
        return result

    def attributed_values(self, report: LiteratureReport) -> list[PaperAttribution]:
        """Every value the report attributes to a paper, once each, for the verify-against-the-PDF list."""
        values: list[PaperAttribution] = []
        for text in (report.summary, *(f.claim for f in report.findings)):
            for item in paper_attributions(text, self.scope, own_source=self.source_key):
                if item not in values:
                    values.append(item)
        return values

    def _page(self, receipt: Receipt, offset: int, tool: str) -> str:
        """One page of a receipt's reading copy, ending at a line break, with where to continue."""
        text, changed = self.store.text_with_note(receipt.handle)
        text = (f"{changed}\n" if changed else "") + (text or "")
        total = len(text)
        start = max(0, min(offset, total))
        end = min(total, start + READ_WINDOW_CHARS)
        if end < total:
            cut = text.rfind("\n", start, end)
            if cut > start:
                end = cut + 1
        header = f"[{receipt.handle}] {receipt.title} — characters {start}–{end} of {total}"
        if end < total:
            footer = f"\n[continue with {tool}(handle='{receipt.handle}', offset={end})]"
        else:
            footer = "\n[end of document]"
        return f"{header}\n\n{text[start:end]}{footer}"

    async def _record(self, event: str, **kwargs: Any) -> None:
        if self._record_event is not None:
            await self._record_event(event, **kwargs)


def librarian_rules(turn: Any, report: LiteratureReport) -> list[str]:
    """Job ``route`` of the librarian's report: a summary; ``succeeded`` lists findings; each finding
    states a claim and names the documents that support it."""
    problems: list[str] = []
    if not report.summary.strip():
        problems.append(EMPTY_SUMMARY)
    if report.status == "succeeded" and not report.findings:
        problems.append(
            "The report declares success but lists no findings. State what the literature "
            "establishes, or declare 'failed' and say in the summary and gaps what blocked you."
        )
    for n, finding in enumerate(report.findings, 1):
        if not finding.claim.strip():
            problems.append(f"Finding {n} has no claim.")
        if not finding.support:
            problems.append(
                f"Finding {n} cites no document. Name the handle(s) of what you read that "
                "supports it, or remove it."
            )
    return problems


def librarian_support(turn: Any, report: LiteratureReport) -> list[str]:
    """Job ``resolve`` of the librarian's report: each finding's support names a document opened in
    this pass (``turn.report``, its provider)."""
    provider = turn.report
    return [
        f"Finding {n} cites '{handle}', which is not a document you opened in this "
        "pass. Open it in this pass with read_paper (or web_fetch) to cite it. A finding's support names "
        "papers and pages; cite a value your toolkit tools returned in the finding's claim. "
        + provider._opened_text()
        for n, finding in enumerate(report.findings, 1)
        for handle in finding.support if handle not in provider.captures
    ]


# ---------------------------------------------------------------------------- the text search


def text_search_definition() -> dict:
    """``text_search``: the local knowledge base of papers earlier runs already read, one definition
    for every unit holding it (the librarian's own; the reviewer's ``papers`` set,
    :func:`text_search_tool`)."""
    return {
        "name": TEXT_SEARCH_TOOL,
        "description": (
            "Search the local knowledge base of papers earlier runs already read; returns "
            "their titles and paths. Open one with read_paper(path=...)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keywords to match."},
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of papers (default 5).",
                },
            },
            "required": ["query"],
        },
    }


async def run_text_search(retrieval: Any, storage: Any, arguments: Mapping[str, Any]) -> ToolOutcome:
    """One ``text_search`` over ``retrieval`` (default the SQLite backend over ``storage``): each
    matching paper's title and local PDF path."""
    from auto_research.retrieval.backend import SqliteRetrievalBackend

    backend = retrieval or SqliteRetrievalBackend(storage)
    try:
        hits = await backend.text_search(
            str(arguments.get("query", "")),
            limit=_int(arguments.get("limit"), 5),
            require_local_path=True,
        )
    except Exception as exc:  # noqa: BLE001 — keep the loop alive
        return ToolOutcome(
            text=f"local text_search failed: {type(exc).__name__}: {exc}", is_error=True
        )
    lines = [f"- {hit.title} — path: {hit.local_path}" for hit in hits if hit.local_path]
    return ToolOutcome(text="\n".join(lines) or "(no local matches)")


def text_search_tool(retrieval: Any, storage: Any, scope: Scope) -> ExtraTool:
    """``text_search`` as an extra tool of a unit's provider (the reviewer's ``papers`` set), its
    outcome receipted under ``scope`` as the record of where the unit looked (never evidence)."""
    from functools import partial

    from auto_research.guard.receipts import Mint, guard_call

    async def execute(arguments: Mapping[str, Any]) -> ToolOutcome:
        return await guard_call(TEXT_SEARCH_TOOL, arguments, scope, partial(run_text_search, retrieval, storage),
                                Mint("result"))

    return text_search_definition(), execute


# ---------------------------------------------------------------------------- helpers


_LIBRARIAN_EXTRA = (
    "Each finding names the documents you read that support it, by handle."
)


def _report_tool_defs() -> tuple[dict, dict]:
    """``edit_report`` (Edit) and ``write_report`` (Write) over the librarian's draft document (A7).

    The block hints are written in ``report_edit.LIBRARIAN_BLOCKS``; the fields they fill are the
    ``LiteratureReport`` the handler validates back into, so what the model writes and what is
    checked cannot drift.
    """
    status = ("succeeded", "failed")
    return (
        edit_tool_def(EDIT_REPORT_TOOL, LIBRARIAN_BLOCKS, status, _LIBRARIAN_EXTRA),
        write_tool_def(LIBRARIAN_BLOCKS, status, _LIBRARIAN_EXTRA),
    )


def _hit_line(number: int, result: SearchResult) -> str:
    year = result.published.year if result.published else "n.d."
    ids = _ids_text(_ids_of(result))
    pdf = "PDF available" if (result.pdf_url or result.full_text_links) else "no PDF link"
    teaser = (result.abstract or "").strip().replace("\n", " ")[:300]
    return f"[hit {number}] {result.title} ({result.source}, {year}; {ids}; {pdf})\n  {teaser}"


def _ids_of(result: SearchResult) -> dict[str, str]:
    ids = {_ID_KEYS[k]: v for k, v in result.identifiers.items() if k in _ID_KEYS and v}
    if result.url:
        ids["url"] = str(result.url)
    return ids


def _ids_text(ids: Mapping[str, str]) -> str:
    return format_ids(ids) or "no identifiers"


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

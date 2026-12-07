"""Binding claims to receipts: the check every role's ``turn_end`` runs over its report prose.

One citing syntax (user ruling 2026-11-03), every form inside ``{{ }}``:

* ``{{src:r12}}`` cites a whole receipt: what a statement without a number rests on.
* ``{{src:r12#/pd/value}}`` is a value reference (user ruling 2026-10-27): the runtime reads the
  value at that JSON pointer of the result the tool returned and renders it
  (:func:`display_value`), so the model never types it; ``#/$args/<name>`` reaches a value the
  call was given (a parameter typed with its reason, or passed by reference).
* ``{{src:r12 "PD = 4.02 ± 0.21 %"}}`` pins an exact span of a text receipt (a value a tool only
  printed, the request's own words).
* ``{{lib:p4 "1.10 ± 0.08" Table 2}}`` attributes a paper's value, with its place.

A number typed outside a citation is text (user ruling 2026-11-28, value boxes): it is shown as
written and never in a box. What the check holds is every citation: it resolves, lies in the unit's
citable scope, a quote is exact and comes from a text the tool declares (never its log, never the
values it returned shown as text), a paper's value carries its place, and a receipt carrying any
flag is cited for nothing. A citation's box (``provenance.boxes``) is drawn by the runtime only: a
reader sees ``⟦evidence 2.72 h#/k⟧`` (:func:`render_values`). A written ``[src:r12]`` is refused as
markup.

The forms are the grammar ``citation.lark`` (:mod:`.syntax` parses a text into its tree); this
module binds each parsed citation to its receipt and checks it; every problem names its line and
column. A written ``⟦`` or ``⟧`` (the delimiters only the runtime draws) is refused by each report
class's parse job (:func:`reserved_problems`).

Everything here is pure: the caller supplies the prose and a :class:`ReceiptLookup`. The same
functions serve every unit (worker, lead, reviewer, librarian); a caller with markup (LaTeX)
extracts prose first.
"""

from __future__ import annotations

import difflib
import math
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from auto_research.provenance.store import is_evidence, is_navigation, not_evidence_name
from auto_research.provenance.syntax import NUMBER_RE, RESERVED, Cite, Doc, parse, print_text
from auto_research.schemas.artifacts import PaperAttribution, Receipt

#: The citing syntax itself is the grammar ``citation.lark``, read by :mod:`.syntax` (rulings
#: 2026-11-28; ``NUMBER_RE`` is the parser's second lexical pass); this module binds and checks what
#: it parses.

#: A paper's place, the only text a locator holds (review 2026-11-03: words or a typed number after
#: a paper's quote were masked from the number scan): "Table 2", "Fig. 3b", "Eq. 4", "§2.1", "p. 7",
#: "Table 2, row 3", "Figs. 2–4".
_PLACE = (r"(?:Tables?|Tab\.|Fig(?:ure)?s?\.?|Eqs?\.?|Equations?|Sec(?:tion)?s?\.?|§|pp?\.|pages?|"
          r"Appendix|App\.|rows?|col(?:umn)?s?\.?|lines?|panels?)\s*[A-Z]?\d+[a-z]?(?:\.\d+)*")
LOCATOR_RE = re.compile(rf"(?:{_PLACE})(?:\s*(?:[–\-,;]|and|of|in)?\s*(?:{_PLACE}|[A-Z]?\d+[a-z]?))*\s*", re.IGNORECASE)

#: Kinds a value is ATTRIBUTED to rather than quoted from (human ruling 2026-09-24: papers are
#: cited, never text-checked). ``{{lib:p3 "4.0 ± 0.2 %" Table 2}}`` names the paper and where in it;
#: the value is recorded for a human to verify against the PDF, not matched against any text.
ATTRIBUTION_KINDS = frozenset({"paper"})

#: Numbers that name things rather than state results. Kept deliberately short (2026-09-24). A
#: report's typed number is text since 2026-11-28 (value boxes), so one reader remains: the CI
#: pipeline's returned-value check (``sandbox.returns``, :func:`ungrounded_numbers`).
_EXEMPT_RES = (
    # "Figure 3", "Figs. 2–5", "Table 1", "Eq. 4"
    re.compile(
        r"\b(?:Fig(?:ure)?s?\.?|Tables?|Eqs?\.?|Equations?)\s*\(?\d+(?:\s*(?:[–\-]|and|,)\s*\d+)*\)?",
        re.IGNORECASE,
    ),
    # a year, which also covers "et al. 2022"
    re.compile(r"(?<![\d.])(?:19|20)\d{2}(?![\d.])"),
    # a sexagesimal right ascension or declination written as a name: "00h00m", "12h34m56.7s"
    re.compile(r"\b\d{1,2}h\d{1,2}m(?:\d{1,2}(?:\.\d+)?s)?"),
    # a list enumerator: "(1) …", "2) …", or "3. " opening a line
    re.compile(r"(?:(?<=^)|(?<=[\s:;,]))\(\d{1,2}\)|^\s*\d{1,2}[.)](?=\s)", re.MULTILINE),
    # a persistent identifier: "arXiv 2101.00001v2", "astro-ph/0601001", a DOI, an ADS bibcode.
    # An arXiv id needs its prefix, or a measured "3456.12345" would read as one.
    re.compile(
        r"\barXiv[:\s]*\d{4}\.\d{4,5}(?:v\d+)?|\b[a-z\-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?"
        r"|\b10\.\d{4,9}/[^\s,;)\]]+|\b\d{4}[A-Za-z&.]{5}[\d.]{4}[A-Z.][\d.]{4}[A-Z]\b"
    ),
    # a hex identifier (an environment fingerprint, a commit SHA): 12+ lowercase hex characters with
    # a letter other than e (`602214076000e12` is a number). The runtime prints these beside every result; restating one is not a value.
    re.compile(r"\b(?=[0-9a-f]*[a-df])[0-9a-f]{12,64}\b"),  # a-d/f: `e` alone is an exponent
    # an environment fingerprint as the runtime prints it, whatever its hex digits: "env:1234e5678901"
    re.compile(r"\benv:[0-9a-f]{6,64}\b"),
    # an HTTP status code named with its reason phrase: "401 Unauthorized", "HTTP 429"
    re.compile(
        r"\bHTTP\s*[1-5]\d\d\b|\b[1-5]\d\d\s+(?:Unauthorized|Forbidden|Not Found|Too Many Requests|"
        r"Bad Request|Internal Server Error|Service Unavailable|Bad Gateway|Gateway Timeout|"
        r"Payment Required|Request Timeout|Conflict|Unprocessable)\b",
        re.IGNORECASE,
    ),
    # an ordinal that names a role, a unit or a step: "worker 0", "DU 2", "round 3", "link 1"
    # (measured live 2026-09-24: "Worker 0 … worker 1" refused in four of ten lead cells)
    re.compile(
        r"\b(?:analyst[ _]?worker|worker|analyst|round|rounds|step|steps|link|links|iteration|"
        r"DU|detector unit|chain link|slot|trial|cell)[ _]?#?\d+\b(?![.,]\d)",
        re.IGNORECASE,
    ),
    # an astronomical source designation: "GRS 1915+105", "4U 1630−47", "Swift J1727.8−1613"
    re.compile(r"\b[0-9]?[A-Z][A-Za-z]{0,6}\s?J?\d{3,4}(?:\.\d+)?[+\-−–]\d{1,4}(?:\.\d+)?\b"),
)

_LIGATURES = str.maketrans({"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"})

#: Mathematical Alphanumeric Symbols (U+1D400–U+1D7FF) fold to their plain letter or digit: PDF
#: extraction emits math-italic 𝜎 where a model types σ (measured on the Docling cache by the
#: librarian session). Only this block is compatibility-folded, never NFKC as a whole — superscripts
#: stay distinct, so 10²³ still never reads as 1023.
_MATH_ALNUM = {
    cp: unicodedata.normalize("NFKC", chr(cp))
    for cp in range(0x1D400, 0x1D800)
    if unicodedata.name(chr(cp), "")
}
_PDF_KINDS = frozenset({"paper", "web"})
_MAX_LISTED = 8



#: Significant digits a value reference displays (user ruling 2026-10-27: fixed by the runtime;
#: the full value is one click away in the report, and ``view_receipt`` for a model).
DISPLAY_DIGITS = 3

#: Significant digits from which a quote restating a returned value is a copy (refused with the
#: pointer to cite) and below which a bare-number quote is refused. A typed number outside a
#: citation is text and is not checked (ruling 2026-11-28).
COPY_MIN_DIGITS = 3


def display_value(value: object) -> str:
    """A referenced value as every reader sees it: an integer whole, a float to
    :data:`DISPLAY_DIGITS` significant digits (``2.72``, ``0.0216``, ``12300``, ``4.3e6`` outside
    1e-3..1e6), a string or a boolean as written. Plain text; a renderer may typeset ``e``."""
    if isinstance(value, bool) or value is None:
        return str(value).lower() if value is not None else "null"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value)
        if value == 0:
            return "0"
        exponent = math.floor(math.log10(abs(value)))
        if abs(round(value, DISPLAY_DIGITS - 1 - exponent)) >= 10.0 ** (exponent + 1):
            exponent += 1  # rounding carried into the next power of ten (9.9996 → 10.0)
        if -3 <= exponent < 6:
            decimals = max(0, DISPLAY_DIGITS - 1 - exponent)
            rounded = round(value, DISPLAY_DIGITS - 1 - exponent)
            return f"{rounded:.{decimals}f}"
        mantissa, _, power = f"{value:.{DISPLAY_DIGITS - 1}e}".partition("e")
        return f"{mantissa}e{int(power)}"
    return str(value)


def _significant_digits(token: str) -> int:
    """Significant digits as written: ``2.00`` has 3, ``100`` has 1 (an integer's trailing zeros
    are placeholders), ``0.0215`` has 3."""
    mantissa = re.split(r"[eE]", token.lstrip("+-−"))[0]
    digits = mantissa.replace(".", "").lstrip("0")
    return len(digits if "." in mantissa else digits.rstrip("0"))


def _as_float(token: str) -> float | None:
    try:
        return float(token.replace("−", "-"))
    except ValueError:
        return None


def _numeric_leaves(value: object, path: str = "") -> Iterable[tuple[float, str]]:
    """Every number in a returned value with its JSON pointer (booleans are not numbers)."""
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        yield float(value), path
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _numeric_leaves(item, f"{path}/{str(key).replace('~', '~0').replace('/', '~1')}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _numeric_leaves(item, f"{path}/{index}")


#: A returned value larger than this is not parsed for references or copies (each turn_end reads it).
_MAX_RETURNED_BYTES = 2_000_000


def _blob_size(store: object, sha256: str) -> int:
    try:
        return store.blob_path(sha256).stat().st_size  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return 0


class ReceiptLookup(Protocol):
    """What the check needs from a receipt store (:class:`~auto_research.provenance.store.ReceiptStore`)."""

    def get(self, handle: str) -> Receipt | None: ...
    def text(self, handle: str) -> str | None: ...
    def verify(self, handle: str) -> str | None: ...


@dataclass(frozen=True)
class Binding:
    """One citation in prose: ``[start, end)`` span, the resolved handle, the quote if pinned."""

    start: int
    end: int
    handle: str
    quote: str | None
    locator: str | None = None
    #: A value reference's JSON pointer (``/pd/value``); ``None`` for a quote or a cite.
    pointer: str | None = None


@dataclass
class BindingResult:
    problems: list[str] = field(default_factory=list)
    bindings: list[Binding] = field(default_factory=list)
    #: Parallel to ``problems``: the report-validation job each problem belongs to (row RC0,
    #: ``guard.jobs``): ``resolve`` (the citation names something readable, as written) or ``evidence``
    #: (what it names may ground the claim).
    jobs: list[str] = field(default_factory=list)

    @property
    def cited(self) -> list[str]:
        return list(dict.fromkeys(b.handle for b in self.bindings))

    def add(self, job: str, problem: str) -> None:
        """Record ``problem`` under ``job`` (``resolve`` or ``evidence``)."""
        self.problems.append(problem)
        self.jobs.append(job)

    def by_job(self, job: str) -> list[str]:
        """The problems of ``job``, in the order found."""
        return [problem for problem, tag in zip(self.problems, self.jobs) if tag == job]


def normalise(text: str, kind: str) -> str:
    """The one normalisation both sides of every comparison go through (never what is rendered).

    NFC, never NFKC: NFKC maps ``10²³`` to ``1023`` and would let a quote match a different
    number. A U+2212 minus before a digit becomes ``-`` (sign-preserving; tools print ASCII).
    Text: whitespace runs collapse to one space. Paper/web (PDF extraction splits number tokens,
    ``4 . 0 ± 0 . 2``): line-end hyphens rejoin, ligatures expand, and whitespace is removed except
    between two digits, where it stays one separator so ``4 02`` never reads as ``402``.
    """
    out = unicodedata.normalize("NFC", text).translate(_MATH_ALNUM)
    out = re.sub(r"−(?=\.?\d)", "-", out)
    if kind in _PDF_KINDS:
        # A hyphen before whitespace and a lowercase letter is a line break inside a word, on either
        # side: the raw ``respec-\ntively`` and the collapsed ``respec- tively`` a hint displays
        # both read as ``respectively``. A letter must precede it, so no number is touched.
        out = re.sub(r"(?<=[A-Za-z])-\s+(?=[a-z])", "", out).translate(_LIGATURES)

        def _space(m: re.Match) -> str:
            before = out[m.start() - 1] if m.start() else ""
            after = out[m.end()] if m.end() < len(out) else ""
            beyond = out[m.end() + 1] if m.end() + 1 < len(out) else ""
            if before.isdigit() and after.isdigit():
                return " "
            # A sign glued to its own number after a number (a table row "0.2 −22") keeps a
            # separator, or the value reads as a range "0.2-22". A sign with space on both sides
            # ("2 - 8") is an operator or a range and still closes up. (Found live by the reviewer.)
            if before.isdigit() and after in "+-" and (beyond.isdigit() or beyond == "."):
                return " "
            return ""

        return re.sub(r"\s+", _space, out)
    return re.sub(r"\s+", " ", out).strip()


def _ok_before(hay: str, i: int, first: str) -> bool:
    if i == 0:
        return True
    prev = hay[i - 1]
    if first.isdigit() or first == ".":
        if prev.isdigit() or prev == ".":
            return False
        if prev in "+-":
            # "+/-0.2" is an error bar and "2-8" a range; only a sign with no number before it
            # makes "0.51" inside "-0.51" a different value.
            before = hay[i - 2] if i >= 2 else ""
            return before == "/" or before.isdigit()
        return True
    if first in "+-":
        return not (prev.isdigit() or prev == ".")  # "10-20" is a range, not "-20"
    return True


def _ok_after(hay: str, j: int, last: str) -> bool:
    if j >= len(hay) or not last.isdigit():
        return True
    nxt = hay[j]
    rest = hay[j + 1 : j + 3]
    if nxt.isdigit():
        return False
    if nxt == "." and rest[:1].isdigit():
        return False
    if nxt in "eE" and re.match(r"[+\-]?\d", rest):
        return False
    return True


def bounded_find(hay: str, needle: str) -> bool:
    """``needle`` occurs in ``hay`` on token boundaries (no "0.51" inside "-0.51" or "10.51")."""
    if not needle:
        return False
    start = 0
    while True:
        i = hay.find(needle, start)
        if i < 0:
            return False
        if _ok_before(hay, i, needle[0]) and _ok_after(hay, i + len(needle), needle[-1]):
            return True
        start = i + 1


def ungrounded_numbers(
    prose: str,
    usable: Mapping[str, str],
    *,
    masked: Sequence[tuple[int, int]] = (),
) -> list[re.Match]:
    """Each number in ``prose`` that no normalised text in ``usable`` carries on token boundaries.

    The CI pipeline's returned-value check (``sandbox.returns``: a tool's returned values against its
    own receipted output); a report's typed number is text since 2026-11-28. A number inside
    ``masked`` or an exempt shape (Figure/Table/Eq. numbers, years, …) is skipped.
    """
    return [m for m in _scanned_numbers(prose, masked) if not any(
        bounded_find(hay, normalise(m.group(), "result")) for hay in usable.values()
    )]


def _scanned_numbers(prose: str, masked: Sequence[tuple[int, int]]) -> list[re.Match]:
    """The numbers the grounding rule checks in a plain text (a tool's output, a page's text): every
    number outside ``masked`` and the exempt shapes."""
    spans = _exempt(prose, masked)
    return [m for m in NUMBER_RE.finditer(prose) if not any(s <= m.start() < e for s, e in spans)]


def _exempt(prose: str, masked: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    spans = list(masked)
    for pattern in _EXEMPT_RES:
        spans.extend(m.span() for m in pattern.finditer(prose))
    return spans


def bind_cite(cite: Cite, own_source: str | None) -> Binding:
    """A parsed citation bound to its writer: ``self:`` resolved to ``own_source`` in a quote or a
    whole cite (a value reference takes a full handle: ``self:`` would resolve to whoever copies it)."""
    handle = cite.handle
    if cite.pointer is None and handle.startswith("self:") and own_source:
        handle = f"{own_source}:{handle.split(':', 1)[1]}"
    return Binding(cite.start, cite.end, handle, cite.quote, cite.locator, cite.pointer)


def parse_bindings(prose: str, *, own_source: str | None = None) -> list[Binding]:
    """Every citation in ``prose`` (:func:`.syntax.parse`), in order, with ``self:`` resolved to
    ``own_source``."""
    return [bind_cite(cite, own_source) for cite in parse(prose).cites]


def _quote_hint(resolved: "_Resolved", handle: str, quote: str, kind: str) -> str:
    """What to tell a model whose quote failed: where it does appear, or the nearest passage.

    Two live cases shaped it (2026-09-24). A quote copied from a *different* receipt than the one
    cited is named with the receipt that holds it. And a checked text that lost a sign the quote
    carries (a PDF text layer dropping a table row's minus) must not be offered as the thing to
    copy, since copying it would put the wrong sign in the report.
    """
    handles = getattr(resolved.lookup, "handles", None)
    if callable(handles):
        for other in handles():
            if other == handle:
                continue
            receipt, _, hay = resolved.entry(other)
            if receipt is not None and hay is not None and bounded_find(
                hay, normalise(quote, receipt.kind)
            ):
                return f" It does appear in {other}; cite that receipt instead."
    resolved.entry(handle)  # the checked read; the hint is drawn from those bytes, not a re-read
    closest = _closest_passage(resolved.raw.get(handle) or "", quote, kind)
    if not closest:
        return ""
    quoted, shown = normalise(quote, kind), normalise(closest, kind)
    for magnitude in re.findall(r"-(\d[\d.]*)", quoted):
        if magnitude in shown and not bounded_find(shown, "-" + magnitude):
            return (
                f" The checked text of {handle} shows {magnitude} without the sign your quote "
                "carries, so its text extraction may have lost the sign. Do not copy the unsigned "
                "form; state the value as the page shows it in prose without a quote, and say in "
                "the uncertainty that the receipt's text lacks the sign."
            )
    return f' The closest passage in {handle} reads: "{closest}".'


def _closest_passage(text: str, quote: str, kind: str = "result") -> str:
    """The receipt passage nearest a failed quote, so a model that cannot see the checked text can
    re-copy it. Quotable by construction: the span is snapped to whole words, a word broken across a
    line is dropped from either end, and words are trimmed until the span itself passes the check
    (found live: a hint ending in ``respec-`` could not match text whose hyphen had been rejoined).
    """
    display = re.sub(r"\s+", " ", unicodedata.normalize("NFC", text).translate(_MATH_ALNUM))
    needle = re.sub(r"\s+", " ", unicodedata.normalize("NFC", quote).translate(_MATH_ALNUM))
    if not display or not needle:
        return ""
    match = difflib.SequenceMatcher(None, display, needle, autojunk=False).find_longest_match(
        0, len(display), 0, len(needle)
    )
    if match.size < 3:
        return ""
    start = max(0, match.a - match.b - 10)
    end = min(len(display), start + len(needle) + 20)
    words = display[start:end].split(" ")
    if start > 0 and display[start - 1] != " ":
        words = words[1:]  # began mid-word
    if end < len(display) and display[end] != " ":
        words = words[:-1]  # ended mid-word
    hay = normalise(text, kind)
    while words and (words[-1].endswith("-") and words[-1] != "-"):
        words = words[:-1]
    while words and words[0].endswith("-") and words[0] != "-" and len(words) > 1:
        words = words[1:]
    trim_end = True
    while words:
        span = " ".join(words).strip()
        if span and bounded_find(hay, normalise(span, kind)):
            return span
        words = words[:-1] if trim_end else words[1:]
        trim_end = not trim_end
    return ""


def _context(prose: str, start: int, end: int) -> str:
    return prose[max(0, start - 30) : end + 15].replace("\n", " ").strip()


class _Resolved:
    """One lookup's answers, computed once per check (hashing and normalising a paper is not free)."""

    def __init__(self, lookup: ReceiptLookup) -> None:
        self.lookup = lookup
        self._entries: dict[str, tuple[Receipt | None, str | None, str | None]] = {}
        #: The raw text each entry was checked against: hints are drawn from these same bytes (F26).
        self.raw: dict[str, str] = {}
        self._returned: dict[str, tuple[object, str | None]] = {}
        self._leaves: dict[str, dict[float, str]] = {}
        #: The report-validation job an entry's problem belongs to (row RC0): ``resolve`` when the
        #: handle names nothing readable as written, ``evidence`` when what it names may not ground.
        self._entry_jobs: dict[str, str] = {}

    def entry_job(self, handle: str) -> str:
        """The job :meth:`entry`'s problem for ``handle`` belongs to (``resolve`` or ``evidence``)."""
        self.entry(handle)
        return self._entry_jobs.get(handle, "resolve")

    def in_run(self, handle: str) -> bool:
        """Whether ``handle`` is a receipt of the run at all (the store behind a scoped lookup)."""
        store = getattr(self.lookup, "store", self.lookup)
        try:
            return store.get(handle) is not None
        except AttributeError:
            return False

    def entry(self, handle: str) -> tuple[Receipt | None, str | None, str | None]:
        """``(receipt, problem, normalised text)``; ``receipt`` is None when it cannot be used."""
        if handle not in self._entries:
            receipt = self.lookup.get(handle)
            self._entry_jobs[handle] = "evidence"
            if receipt is None and not self.in_run(handle):
                # A handle that names no receipt of the run is not read as written (resolve, row
                # RC0c); one of the run outside the unit's citable scope is an evidence matter.
                self._entry_jobs[handle] = "resolve"
                self._entries[handle] = (None, (
                    f"cites {handle}, which is not a receipt of this run. Copy each handle exactly as a "
                    "tool result or report shows it."), None)
            elif receipt is None:
                self._entries[handle] = (None, f"cites {handle}, which is not a receipt you can cite.", None)
            elif not is_evidence(receipt):
                # Recorded, never evidence (human ruling 2026-09-25): what a role read, searched,
                # was told or ran in the shell shows where to look; only what the analysis produced
                # backs a number. In scope it is skipped silently; cited, it is named.
                what = not_evidence_name(receipt, f"a {receipt.produced_by} return")
                self._entries[handle] = (None, (
                    f"cites {handle}, {what}: it shows where to look, not evidence. Cite the toolkit "
                    "result the value came from, or attribute the paper with its place in it; state "
                    "anything else without a value."
                ), None)
            else:
                problem, text = self._checked_text(handle, receipt)
                if problem:
                    self._entry_jobs[handle] = "resolve"  # its bytes no longer read as minted
                    self._entries[handle] = (None, problem, None)
                else:
                    if text is not None:
                        self.raw[handle] = text
                    hay = normalise(text, receipt.kind) if text is not None else None
                    self._entries[handle] = (receipt, None, hay)
        return self._entries[handle]

    def returned(self, handle: str) -> tuple[object, str | None]:
        """``(value, problem)``: what the tool returned for a usable cited result. ``problem`` says
        why a reference into it cannot be read (not a toolkit result, text only, changed bytes)."""
        if handle not in self._returned:
            from auto_research.provenance.refs import RefError, passable, returned_value

            receipt, problem, _ = self.entry(handle)
            store = getattr(self.lookup, "store", self.lookup)
            if receipt is None:
                self._returned[handle] = (None, problem.removeprefix("cites ") if problem else None)
            elif receipt.returned_sha256 and _blob_size(store, receipt.returned_sha256) > _MAX_RETURNED_BYTES:
                self._returned[handle] = (None, (
                    f"{handle} returned more than {_MAX_RETURNED_BYTES // 1_000_000} MB; reference a "
                    "result that summarises it"))
            elif not (passable(store, handle) or receipt.kind == "commit"):  # a commit's record is JSON
                self._returned[handle] = (None, (
                    f"{handle} is a {receipt.kind} receipt, not a toolkit result that returned values; "
                    "cite it as {{handle}} or quote its text"))
            else:
                try:
                    self._returned[handle] = (returned_value(store, handle), None)
                except RefError as exc:
                    self._returned[handle] = (None, str(exc))
                except ValueError as exc:  # stored bytes that are not JSON
                    self._returned[handle] = (None, f"{handle}'s returned value cannot be read ({exc})")
                except AttributeError:  # a duck-typed lookup with no stored bytes to read
                    self._returned[handle] = (None, f"{handle} keeps no returned values here")
        return self._returned[handle]

    def leaves(self, handle: str) -> dict[float, str]:
        """``{number: pointer}`` for every number a cited result returned that its call was not
        given (an echoed argument is the caller's parameter, not a result to copy)."""
        if handle not in self._leaves:
            value, problem = self.returned(handle)
            held: dict[float, str] = {}
            if problem is None:
                from auto_research.provenance.refs import received_arguments

                store = getattr(self.lookup, "store", self.lookup)
                try:  # read as the tool received them: a value a reference carried was given too
                    given = {number for number, _ in _numeric_leaves(received_arguments(store, handle))}
                except (ValueError, AttributeError):
                    given = set()
                for number, pointer in _numeric_leaves(value):
                    if number not in given:
                        held.setdefault(number, pointer)
            self._leaves[handle] = held
        return self._leaves[handle]

    def listing(self, handle: str) -> Receipt | None:
        """The receipt of a listing tool's call the unit may cite (:func:`~.store.is_navigation`):
        what it returned is navigation, never evidence, but ``{{handle#/$args/…}}`` describes what
        the call was given, a choice (main's call D2, 2026-11-28)."""
        receipt = self.lookup.get(handle)
        return receipt if receipt is not None and is_navigation(receipt) else None

    def _checked_text(self, handle: str, receipt) -> tuple[str | None, str | None]:
        """The problem refusing this citation, or the text it is checked against.

        One read: the bytes checked against the receipt are the bytes the quote is matched in
        (F26), so nothing can be swapped between the two. A citation whose bytes changed since its
        receipt is refused -- it would ground a number on bytes no receipt vouches for.
        """
        from auto_research.provenance.store import TEXT_KINDS, checkable_text

        if receipt.source_path is not None:  # a paper/page: its original file is checked too
            problem = self.lookup.verify(handle)
            if problem:
                return problem, None
        read_fn = getattr(self.lookup, "read", None)
        if read_fn is None:  # a duck-typed lookup without the one-read path
            problem = self.lookup.verify(handle)
            return (problem, None) if problem else (None, self.lookup.text(handle))
        read = read_fn(handle)
        if read is None or read.data is None:
            return (read.note if read is not None else f"{handle} is not a receipt in this run."), None
        if read.changed:
            return (f"{handle}: the bytes at {receipt.path} no longer match the hash recorded when "
                    "it was produced."), None
        if receipt.kind in TEXT_KINDS or receipt.kind in ("data", "commit"):
            return None, checkable_text(read.data)
        return None, None


def _reference_problem(resolved: "_Resolved", binding: Binding, receipt: Receipt | None) -> tuple[str, str] | None:
    """Why a value reference cannot stand, as ``(job, text)``, or ``None``: its result is flagged, or
    a value it passed into the call came from a flagged one (``evidence``); it returned no values or
    holds no single value at the pointer (``resolve``). A value equal to an argument of its call is
    no echo to refuse: its box says what it is (a choice, or fixed when the manifest's default gave
    it; value boxes, rulings 2026-11-28). ``receipt``: the cited receipt, a listing's for an ``$args``
    reference."""
    from auto_research.provenance.refs import RefError, passable

    ref = f"{{{{{binding.handle}#{binding.pointer}}}}}"
    given = is_args(binding.pointer or "")
    # One rule for every flag (main's call on value boxes row 4, 2026-11-28): a flagged receipt
    # describes, never grounds or boxes, so a value its call was given is refused too; a value passed
    # in by reference carries what it was read from, so the flags rule applies to that source as well.
    carried = _carried(resolved, binding) if given else []
    if receipt is not None and receipt.flags:
        return "evidence", (f"{ref} reads {binding.handle}, which is marked {', '.join(receipt.flags)}; a value "
                            "from it cannot support a claim. Reference a result without that mark.")
    store = getattr(resolved.lookup, "store", resolved.lookup)
    for source in carried:
        marked = getattr(store.get(source), "flags", None)
        if marked:
            return "evidence", (f"{ref} reads a value passed into the call from {source}, which is marked "
                                f"{', '.join(marked)}; a value from it cannot support a claim. Reference a "
                                "result without that mark.")
    if given:
        # The call's arguments, not what it returned: the returned value's size is no bar. Any toolkit
        # call's, a listing's included (D2: what a call was given is a choice).
        if receipt is None or not (passable(store, binding.handle) or is_navigation(receipt)):
            entry_problem = resolved.entry(binding.handle)[1]
            return "resolve", f"{ref} cannot be read: {(entry_problem or 'not a toolkit result').removeprefix('cites ')}."
        value = None
    else:
        value, problem = resolved.returned(binding.handle)
        if problem:
            return "resolve", f"{ref} cannot be read: {problem}."
    try:
        found = _at(resolved, binding, value)
    except RefError as exc:
        return "resolve", f"{ref} cannot be read: {exc}"
    if isinstance(found, (dict, list)):
        inside = ", ".join(map(str, list(found)[:20])) if isinstance(found, dict) else f"0..{len(found) - 1}"
        return "resolve", (f"{ref} points at a {type(found).__name__}, not one value; point at a value inside "
                           f"it ({inside}).")
    return None


def _carried(resolved: "_Resolved", binding: Binding) -> list[str]:
    """The receipts the ``$args`` argument a reference names was passed from by ``$ref`` (none for a
    value typed into the call)."""
    from auto_research.provenance.refs import ARGS_POINTER, call_arguments, refs_in, split_ref

    name = (binding.pointer or "")[len(ARGS_POINTER) + 1:].split("/", 1)[0].replace("~1", "/").replace("~0", "~")
    try:
        args = call_arguments(getattr(resolved.lookup, "store", resolved.lookup), binding.handle)
    except (ValueError, AttributeError, OSError):
        return []
    raw = args.get(name) if isinstance(args, dict) else None
    return list(dict.fromkeys(split_ref(text)[0] for text in refs_in(raw)))


def referenced_value(resolved_or_lookup: "_Resolved | ReceiptLookup", binding: Binding) -> object:
    """The value a reference the check accepted names (raises when it cannot be read)."""
    resolved = resolved_or_lookup if isinstance(resolved_or_lookup, _Resolved) else _Resolved(resolved_or_lookup)
    if is_args(binding.pointer or ""):
        return _at(resolved, binding, None)  # the call's arguments, not what it returned
    value, problem = resolved.returned(binding.handle)
    if problem:
        raise ValueError(problem)
    return _at(resolved, binding, value)


def is_args(pointer: str) -> bool:
    """Whether a reference's pointer reads the call's arguments (``/$args…``), not what it returned."""
    from auto_research.provenance.refs import ARGS_POINTER

    return pointer == ARGS_POINTER or pointer.startswith(ARGS_POINTER + "/")


def _at(resolved: "_Resolved", binding: Binding, returned: object) -> object:
    """The value a reference names: in the result's returned value, or under ``/$args`` in the
    arguments its call ran with, any argument as the call recorded it (a value given to the call,
    which describes it and grounds no result; user ruling 4, 2026-11-23)."""
    from auto_research.provenance.refs import ARGS_POINTER, _pointer, argument_value

    pointer = binding.pointer or ""
    if is_args(pointer):  # what the call was given, any argument as recorded (user ruling 4)
        return argument_value(getattr(resolved.lookup, "store", resolved.lookup), binding.handle, pointer,
                              given=True)
    return _pointer(returned, pointer, binding.handle)


def _copies(
    resolved: "_Resolved", text: str, handles: Iterable[str], *, min_digits: int = COPY_MIN_DIGITS
) -> str:
    """The references for each number in ``text`` of ``min_digits``+ significant digits that one of
    ``handles`` returned, joined; empty when none is a copy."""
    found: list[str] = []
    handles = list(handles)
    for m in NUMBER_RE.finditer(text):
        token = m.group()
        number = _as_float(token)
        if number is None or _significant_digits(token) < min_digits or not re.search(r"[.eE]", token):
            continue  # an integer (a count, an identifier, a channel) is a parameter, as in a tool call
        # A value the call was given is no copy: the quote shows it as a choice (its box).
        refs = [f"{{{{{h}#{leaves[number]}}}}}" for h in handles
                if number in (leaves := resolved.leaves(h))]
        if refs:
            found.append(" or ".join(dict.fromkeys(refs[:3])))
    return "; ".join(dict.fromkeys(found))


def _where(label: str, doc: Doc, offset: int) -> str:
    """How a problem names its place: the text's label and the line:col of ``offset`` in it."""
    at = doc.at(offset)
    return f"{label}, line {at.line}:{at.column}"


def _labelled(where: str, problem: tuple[str, str]) -> tuple[str, str]:
    job, text = problem
    return job, f"{where}: {text}"


def reserved_problems(text: str | Doc, label: str) -> list[str]:
    """A reserved delimiter (``⟦`` or ``⟧``, drawn only by the runtime) written in ``text`` outside a
    quote's span: each named by its line:col, up to ``_MAX_LISTED``, then a count (rulings
    2026-11-28). Every report class's parse job runs this over each text it judges."""
    doc = text if isinstance(text, Doc) else parse(text)
    reserved = [d for d in doc.diagnostics if d.code == "reserved"]
    named = [f"{label}, {d.range}: {d.message}; {d.fix}." for d in reserved[:_MAX_LISTED]]
    if len(reserved) > _MAX_LISTED:
        named.append(f"{label}: and {len(reserved) - _MAX_LISTED} more ⟦ or ⟧; write each value as "
                     "{{handle#/pointer}}.")
    return named


def check_bindings(
    prose: str,
    lookup: ReceiptLookup,
    *,
    own_source: str | None = None,
    label: str = "this text",
    _resolved: _Resolved | None = None,
) -> BindingResult:
    """Check every citation of one piece of prose; return its problems, each naming its line:col,
    and its bindings. A number typed outside a citation is text and is not checked (user ruling
    2026-11-28)."""
    from auto_research.provenance.boxes import quote_refusal

    resolved = _resolved or _Resolved(lookup)
    doc = parse(prose)
    result = BindingResult(bindings=[bind_cite(cite, own_source) for cite in doc.cites])

    for binding in result.bindings:
        where = _where(label, doc, binding.start)
        receipt, problem, hay = resolved.entry(binding.handle)
        if receipt is None and is_args(binding.pointer or ""):
            # What a listing's call was given is a choice (D2), though what it returned is navigation.
            listing = resolved.listing(binding.handle)
            if listing is not None:
                receipt, problem, hay = listing, None, None
        if receipt is None:
            result.add(resolved.entry_job(binding.handle), f"{where}: {problem}")
            continue
        if receipt.flags and not is_args(binding.pointer or ""):
            if binding.pointer is not None:
                result.add(*_labelled(where, _reference_problem(resolved, binding, receipt)))
            elif binding.quote is not None:
                result.add("evidence",
                    f"{where}: quotes {binding.handle}, which is marked {', '.join(receipt.flags)}; a "
                    "value from it cannot support a claim. Cite it to describe what happened, and "
                    "take the numbers from a receipt without that mark."
                )
            continue
        if binding.pointer is not None:
            problem = _reference_problem(resolved, binding, receipt)
            if problem:
                result.add(*_labelled(where, problem))
            continue
        if binding.quote is None:
            continue
        if receipt.kind in ATTRIBUTION_KINDS:
            if not binding.locator:
                result.add("evidence",
                    f'{where}: attributes "{binding.quote}" to {binding.handle} without saying where '
                    "in it the value is. Add the table, figure, section or page after the quote, "
                    f'e.g. {{{{{binding.handle} "{binding.quote}" Table 2}}}}.'
                )
            elif not LOCATOR_RE.fullmatch(binding.locator):
                result.add("evidence",
                    f'{where}: {{{{{binding.handle} "{binding.quote}" {binding.locator}}}}} holds more than '
                    "a place after its quote. The place is a table, figure, equation, section or page "
                    "(Table 2, Fig. 3, Eq. 4, §2.1, p. 7); write the rest of the sentence outside the citation."
                )
            continue
        if binding.locator:
            # Only a paper takes a place after its quote. Anything else there was text the check
            # never read: in run faraday-refs-20261026, 46 of 83 numbers sat after a quoted key
            # (``{{h "key": 2.71}}``), unchecked and dropped from the rendered report.
            value, _ = resolved.returned(binding.handle)
            key = binding.quote.strip()
            ref = (_copies(resolved, binding.locator, [binding.handle], min_digits=1)
                   or (f"{{{{{binding.handle}#/{key}}}}}" if isinstance(value, dict) and key in value
                       else f"{{{{{binding.handle}#/<key>}}}}"))
            result.add("evidence",
                f'{where}: {{{{{binding.handle} "{binding.quote}"…}}}} has text after its quote '
                f'("{binding.locator}"). Only a paper takes a place there. For a value the tool '
                f"returned, write {ref}; the runtime fills the value in."
            )
            continue
        # A quote comes from a text the tool declares: never its log (ruling 1), never the values it
        # returned shown as text (C2), whatever its scope.
        refusal = quote_refusal(getattr(lookup, "store", lookup), binding)
        if refusal:
            result.add("evidence", f"{where}: {refusal}")
            continue
        bare = binding.quote.strip()
        if NUMBER_RE.fullmatch(bare) and _significant_digits(bare) < COPY_MIN_DIGITS:
            result.add("evidence",
                f'{where}: the quote "{bare}" is a bare number, which a receipt can hold by chance. '
                f'Quote the words that say what it is, e.g. {{{{{binding.handle} "n_bins = {bare}"}}}}, '
                "or reference the value a tool returned."
            )
            continue
        copied = _copies(resolved, binding.quote, [binding.handle])
        if copied:
            result.add("evidence",
                f'{where}: the quote "{binding.quote}" restates values {binding.handle} returned. '
                f"Write each as a reference, which the runtime fills in: {copied}."
            )
            continue
        if hay is None:
            result.add("resolve",
                f"{where}: quotes {binding.handle}, a {receipt.kind} with no text to quote. Cite it "
                f"as {{{{{binding.handle}}}}} instead."
            )
        elif not bounded_find(hay, normalise(binding.quote, receipt.kind)):
            hint = _quote_hint(resolved, binding.handle, binding.quote, receipt.kind)
            result.add("resolve",
                f'{where}: the quote "{binding.quote}" is not in {binding.handle} as written. Copy '
                f"it exactly from that receipt, sign and digits included.{hint}"
            )
    # What the parser read as no citation: the first is named (its text shows every form).
    if (left := next((d for d in doc.diagnostics if d.code in ("open", "close", "markup")), None)) is not None:
        start, end = left.range.start.offset, left.range.end.offset
        shown = (f"`{prose[start:end]}`" if left.code == "markup"
                 else f"…{_context(prose, start, start + 2)}…")
        result.add("resolve",
            f"{label}, {left.range}: {shown} is markup the check reads as nothing. Every citation is "
            "written inside {{ }}: one value a tool returned is {{handle#/key}} with the full handle (a "
            "value shown to you as ⟦evidence 2.72 handle#/key⟧ is written {{handle#/key}}); a whole result "
            'is {{handle}}; a quote is {{handle "exact text"}}; a paper\'s value {{lib:p4 "value" Table 2}}.'
        )
    return result


def check_report_fields(
    fields: Mapping[str, str | Sequence[str] | None],
    lookup: ReceiptLookup,
    *,
    own_source: str | None = None,
) -> BindingResult:
    """Check every citation of a report's prose fields, each list item labelled on its own
    (``finding 2``), with one lookup's answers shared across them."""
    resolved = _Resolved(lookup)
    merged = BindingResult()
    for name, value in fields.items():
        if not value:
            continue
        if isinstance(value, str):
            items = [(name, value)]
        else:
            items = [(f"{name[:-1] if name.endswith('s') else name} {i}", text) for i, text in enumerate(value, 1)]
        for label, text in items:
            part = check_bindings(text, lookup, own_source=own_source, label=label, _resolved=resolved)
            merged.problems.extend(part.problems)
            merged.jobs.extend(part.jobs)
            merged.bindings.extend(part.bindings)
    return merged


def render_bindings(
    prose: str,
    *,
    own_source: str | None = None,
    quote: Callable[[str], str] = lambda q: q,
    cite: Callable[[str], str] = lambda h: f"[{h}]",
    value: Callable[[Binding], str] | None = None,
) -> str:
    """Replace each binding with its rendered form: a quote by ``quote(text)``, a cite by
    ``cite(handle)``, a value reference by ``value(binding)`` (left as written without one); the
    text between them as written."""
    doc = parse(prose)
    printed: dict[int, str] = {}
    for c in reversed(doc.cites):
        binding = bind_cite(c, own_source)
        if binding.pointer is None:
            printed[c.start] = quote(binding.quote) if binding.quote is not None else cite(binding.handle)
        elif value is not None:
            printed[c.start] = value(binding)
    return print_text(doc, lambda c: printed.get(c.start), lambda text: text)


#: How the model's view prints a reserved delimiter a writer typed: as a plain bracket, so only the
#: runtime ever shows a reader ⟦ ⟧ (rulings 2026-11-28). Channel texts are escaped the same way.
_AGENT_ESCAPE = str.maketrans({"⟦": "[", "⟧": "]"})


def escape_reserved(text: str) -> str:
    """``text`` with each ⟦ and ⟧ printed as [ and ]: what a model reads of text a writer typed (a
    report's prose, a quote's span, a channel message), so only the runtime draws a box."""
    return text.translate(_AGENT_ESCAPE)


def _written(binding: Binding) -> str:
    """A bound citation written back in the citing syntax (``self:`` resolved)."""
    if binding.pointer is not None:
        return f"{{{{{binding.handle}#{binding.pointer}}}}}"
    place = f" {binding.locator}" if binding.locator else ""
    return f'{{{{{binding.handle} "{binding.quote}"{place}}}}}'


def boxed_parts(lookup: ReceiptLookup, binding: Binding, *,
                _resolved: "_Resolved | None" = None) -> tuple[str, str, str, str | None] | None:
    """The box one citation is drawn in, as its parts ``(box, shown, handle, locator)``: the one
    decision every reader's view prints from (:func:`boxed_citation` for an agent,
    :func:`text_segments` for the UI). ``shown`` is the value at the pointer (:func:`display_value`)
    or a quote in its quote marks, a ⟦ or ⟧ in it printed as a bracket; ``handle`` carries the
    pointer (``h#/k``); ``locator`` a paper value's place, else ``None``.

    A box is drawn only for a citation that stands, the same :func:`check_bindings` a report's
    ``turn_end`` runs, against ``lookup`` (the reader's scope): a brief's citation, checked for its
    handle only, gets no box for a quote its receipt does not hold (review F1). An evidence box is
    drawn only for a value whose chain reaches a store object (``boxes.store_end``; row 6 review F5);
    a value a tool computed only from chosen inputs is a choice (``boxes.lineage``, ruling 6).
    ``None`` for a citation with no box (a whole receipt, one that does not stand, a receipt that
    grounds nothing, evidence whose chain reaches no store object): it reads as written. The value
    comes from the receipt, never from the writer."""
    from auto_research.provenance.boxes import box_of
    from auto_research.provenance.refs import RefError

    if binding.pointer is None and binding.quote is None:
        return None
    resolved = _resolved or _Resolved(lookup)
    try:
        if check_bindings(_written(binding), lookup, _resolved=resolved).problems:
            return None
        boxed = box_of(lookup, binding)
        if boxed.box is None or boxed.refusal:
            return None
        if boxed.box == "evidence" and boxed.store_object is None:
            return None  # evidence only once its chain reaches the store (row 6 review F5; the lineage job's rule)
        if binding.pointer is not None:
            value = display_value(referenced_value(resolved, binding))
            return boxed.box, escape_reserved(value), f"{binding.handle}#{binding.pointer}", None
    except (RefError, ValueError, OSError):  # a read the check already named reads as written
        return None
    locator = escape_reserved(binding.locator) if binding.locator else None
    return boxed.box, f'"{escape_reserved(binding.quote or "")}"', binding.handle, locator


def draw_box(box: str, shown: str, handle: str, locator: str | None = None) -> str:
    """A box as an agent reads it: ``⟦<box> <shown> <handle>[ <locator>]⟧``."""
    return f"⟦{box} {shown} {handle}{f' {locator}' if locator else ''}⟧"


def boxed_citation(lookup: ReceiptLookup, binding: Binding, *, _resolved: "_Resolved | None" = None) -> str | None:
    """One citation as a model reads it, in the box the runtime decided (:func:`boxed_parts`):
    ``⟦evidence 2.72 h#/k⟧``, ``⟦choice 0.9 h#/$args/cl⟧``, ``⟦fixed 2 h#/$args/band/0⟧``, a quote
    ``⟦evidence "kT = 1.23" h⟧``, a paper's value ``⟦paper "1.10 ± 0.08" lib:p4 Table 2⟧``; ``None``
    for a citation with no box (it reads as written)."""
    parts = boxed_parts(lookup, binding, _resolved=_resolved)
    return draw_box(*parts) if parts is not None else None


def render_values(prose: str, lookup: ReceiptLookup, *, own_source: str | None = None) -> str:
    """The text a model reads (the agent view's printer, from the parsed text only): each citation
    with a value in its box (:func:`boxed_citation`), so a reader reasons with the value, sees what
    it is (evidence, a choice, fixed by the code, a paper's), and opens its source with
    ``view_receipt``. A number typed outside a citation reads as text; a whole cite, and a citation
    with no box, as written; a ⟦ or ⟧ the writer typed prints as a bracket."""
    if "{{" not in prose and not any(mark in prose for mark in RESERVED):
        return prose
    resolved = _Resolved(lookup)
    return print_text(parse(prose), lambda c: boxed_citation(lookup, bind_cite(c, own_source), _resolved=resolved),
                      escape_reserved)


def text_segments(prose: str, lookup: ReceiptLookup, *, own_source: str | None = None) -> list:
    """The text a reader reads, as segments (``schemas.run_view``): plain text, and each citation the
    runtime boxes as a ``BoxSegment`` (the UI's view; step 6b). The sibling of :func:`render_values`
    over the same parse and the same printer (``syntax.print_text``) and the same decision
    (:func:`boxed_parts`): the segments drawn back (a box as :func:`draw_box`) are its text, character
    for character, so a ⟦ or ⟧ a writer typed reads as a bracket and a citation with no box as
    written."""
    from auto_research.schemas.run_view import BoxSegment, PlainSegment

    out: list = []

    def plain(text: str) -> str:
        text = escape_reserved(text)
        if text:
            if out and isinstance(out[-1], PlainSegment):
                out[-1] = PlainSegment(text=out[-1].text + text)
            else:
                out.append(PlainSegment(text=text))
        return text

    if "{{" not in prose and not any(mark in prose for mark in RESERVED):
        plain(prose)
        return out
    resolved = _Resolved(lookup)

    def cite(c: Cite) -> str | None:
        parts = boxed_parts(lookup, bind_cite(c, own_source), _resolved=resolved)
        if parts is None:
            return None  # printed as written, through ``plain``
        box, shown, handle, locator = parts
        out.append(BoxSegment(kind=box, shown=shown, handle=handle, locator=locator))
        return draw_box(*parts)

    print_text(parse(prose), cite, plain)
    return out


def json_segments(document: Any, lookup: ReceiptLookup | None, *, indent: int | None = None) -> list[dict]:
    """A JSON document as its reader reads it, as recorded segments (step 6b, main's ruling 1): the text
    ``json.dumps(document, ensure_ascii=False, indent=indent)`` prints with each string value printed for
    its reader (:func:`render_values` over ``lookup``; as it is without one), split into plain text and the
    boxes the runtime drew. Each segment is the dict of a ``schemas.run_view`` segment (``{"type":
    "plain", "text"}``, ``{"type": "box", "kind", "shown", "handle", "locator"}``), a box with ``drawn``
    too: the characters the reader read for it, inside a JSON string escaped as JSON escapes them
    (``"``, ``\\``, a newline), while ``shown`` holds the value as the receipt does. So
    :func:`print_segments` gives back the very text, and a reader of the record (the UI) shows the value,
    never its escapes. Keys and the document's layout are ``json``'s own: each string is marked, the
    document dumped, and each mark printed back from its string's segments (JSON escapes character by
    character, so a string's escaped segments join to its escaped whole)."""
    import json
    import uuid

    nonce = uuid.uuid4().hex
    strings: list[str] = []

    def mark(value: Any) -> Any:
        if isinstance(value, str):
            strings.append(value)
            return f"\ue000{nonce}{len(strings) - 1}\ue001"
        if isinstance(value, list):
            return [mark(item) for item in value]
        if isinstance(value, dict):
            return {key: mark(item) for key, item in value.items()}
        return value

    def escaped(text: str) -> str:
        return json.dumps(text, ensure_ascii=False)[1:-1]

    out: list[dict] = []

    def plain(text: str) -> None:
        if not text:
            return
        if out and out[-1]["type"] == "plain":
            out[-1] = {"type": "plain", "text": out[-1]["text"] + text}
        else:
            out.append({"type": "plain", "text": text})

    dumped = json.dumps(mark(document), ensure_ascii=False, indent=indent)
    at = 0
    for found in re.finditer(f'"\ue000{nonce}(\\d+)\ue001"', dumped):
        plain(dumped[at:found.start()] + '"')
        value = strings[int(found[1])]
        if lookup is None:
            plain(escaped(value))
        else:
            for part in text_segments(value, lookup):
                if part.type == "plain":
                    plain(escaped(part.text))
                else:
                    out.append({**part.model_dump(mode="json"),
                                "drawn": escaped(draw_box(part.kind, part.shown, part.handle, part.locator))})
        plain('"')
        at = found.end()
    plain(dumped[at:])
    return out


def print_segments(segments: Sequence[Mapping[str, Any]]) -> str:
    """The text recorded ``segments`` (:func:`json_segments`) print: each plain text as it is, each box
    as its reader read it (``drawn``, else :func:`draw_box` of its parts)."""
    return "".join(
        str(s["text"]) if s.get("type") == "plain"
        else str(s.get("drawn") or draw_box(s["kind"], s["shown"], s["handle"], s.get("locator")))
        for s in segments)


def paper_attributions(
    prose: str, lookup: ReceiptLookup, *, own_source: str | None = None
) -> list[PaperAttribution]:
    """Every value the prose attributes to a paper, for the report's verify-against-the-PDF list.

    Only attributions that resolve to a visible paper receipt and carry a locator are returned —
    the ones the check accepted. An attributed value is **not** verified by anything here; this list
    is what makes checking it cheap for a human.
    """
    out: list[PaperAttribution] = []
    for binding in parse_bindings(prose, own_source=own_source):
        if binding.quote is None or not binding.locator:
            continue
        receipt = lookup.get(binding.handle)
        if receipt is not None and receipt.kind in ATTRIBUTION_KINDS:
            out.append(PaperAttribution(
                handle=binding.handle, value=binding.quote, locator=binding.locator
            ))
    return out


#: Former name, kept so an import written against it still resolves.
Attribution = PaperAttribution

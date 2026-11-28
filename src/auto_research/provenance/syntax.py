"""The report-text parser: a written text as a tree of text, numbers and citations.

The citing syntax (CLAUDE.md §7 "One citing syntax") is one grammar, ``citation.lark`` (its version
:data:`GRAMMAR_VERSION`), read by the ``lark`` wheel (rulings 2026-11-28). The stages, after Pylance:

* **lex**: tokens with positions; ``⟦`` and ``⟧`` are a token class of their own (``RESERVED``,
  the delimiters only the runtime draws), never matched as text (inside a quote's span they are the
  quoted text's own, grammar version 2);
* **parse**: :func:`parse` returns a :class:`Doc`, its nodes :class:`Text`, :class:`Number` and
  :class:`Cite` in source order, with every problem of the text as a :class:`Diagnostic` (code,
  severity, range, message, fix) in one pass: a ``{{`` that opens no valid citation is a syntax
  error naming the forms expected, and reading resumes right after it;
* bind and check live with the callers (``provenance.bindings``: handles resolved against the run's
  receipts, the report jobs' checks); print: :func:`print_text`, from the tree only, each view
  escaping its text nodes its own way.

Pure and cached: a text parses to the same immutable :class:`Doc` every time.
"""

from __future__ import annotations

import bisect
import functools
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

#: The grammar's version; ``citation.lark`` states the same number in its header (a test pins both).
GRAMMAR_VERSION = 2
GRAMMAR_PATH = Path(__file__).with_name("citation.lark")

#: The delimiters the runtime draws around a value it shows a reader; reserved in written text.
RESERVED = ("⟦", "⟧")

#: A number in prose. A sign counts only when it is not glued to a word or a closing bracket, so
#: the hyphen in "DU-3" is not read as a minus. (``bindings.NUMBER_RE``; a second lexical pass
#: over everything outside a citation.)
NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(?<![A-Za-z]-)(?:(?<![A-Za-z0-9_.)\]])[+\-−](?=\.?\d))?"
    r"\d+(?:\.\d+)?(?:[eE][+\-−]?\d+)?"
)


@dataclass(frozen=True)
class Position:
    """A place in a text: the character offset, and its 1-based line and column."""

    offset: int
    line: int
    column: int


@dataclass(frozen=True)
class Range:
    start: Position
    end: Position

    def __str__(self) -> str:
        return f"line {self.start.line}:{self.start.column}"


#: What a diagnostic is: ``reserved`` (⟦ or ⟧ written), ``open`` (a ``{{`` that opens no valid
#: citation), ``close`` (a ``}}`` closing none), ``markup`` (a bracketed handle, ``[h#/k]`` or
#: ``[… h …]``).
Code = Literal["reserved", "open", "close", "markup"]


@dataclass(frozen=True)
class Diagnostic:
    """One problem of a text, as data: what it is, how bad, where, what is wrong and what to write."""

    code: Code
    severity: Literal["error"]
    range: Range
    message: str
    fix: str
    #: The forms the parser could have read where it stopped (an ``open`` diagnostic only).
    expected: tuple[str, ...] = ()


@dataclass(frozen=True)
class Text:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Number:
    """A number outside every citation (``NUMBER_RE``), as written."""

    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Cite:
    """One citation, ``[start, end)``: the handle as written (``self:`` unresolved), and one of a
    ``pointer`` (``/pd/value``, ``/$args/x``, ``""`` for the whole value) or a ``quote`` (with its
    ``locator``, the text after it, stripped; ``None`` when empty); neither for a whole receipt."""

    start: int
    end: int
    handle: str
    pointer: str | None = None
    quote: str | None = None
    locator: str | None = None

    @property
    def form(self) -> Literal["value", "quote", "whole"]:
        return "value" if self.pointer is not None else "quote" if self.quote is not None else "whole"


Node = Text | Number | Cite


@dataclass(frozen=True)
class Doc:
    """A parsed text: its source, its nodes in order (they tile the source), its diagnostics in
    source order."""

    source: str
    nodes: tuple[Node, ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def cites(self) -> tuple[Cite, ...]:
        return tuple(n for n in self.nodes if isinstance(n, Cite))

    @property
    def numbers(self) -> tuple[Number, ...]:
        return tuple(n for n in self.nodes if isinstance(n, Number))

    def at(self, offset: int) -> Position:
        """The line and column of ``offset`` in the source (a problem names where it is)."""
        return _Lines(self.source).at(offset)


# ── lex + parse ─────────────────────────────────────────────────────────────────────────────────

#: How a terminal the parser could have read next is named in a diagnostic.
_EXPECTED = {
    "HANDLE": "a handle (source:r12)",
    "POINTER": "#/key",
    "QUOTE": '"exact text"',
    "LOCATOR": "a place (Table 2)",
    "CLOSE": "}}",
    "_WS": "a space",
}
_FORMS = '{{handle}}, {{handle#/key}}, {{handle "exact text"}} or {{lib:p4 "value" Table 2}}'


@functools.lru_cache(maxsize=1)
def _parser():
    from lark import Lark

    return Lark(GRAMMAR_PATH.read_text(encoding="utf-8"), parser="lalr", lexer="contextual",
                start=["start", "outside"], maybe_placeholders=False)


class _Lines:
    """Offsets to 1-based line and column."""

    def __init__(self, source: str) -> None:
        self.starts = [0] + [i + 1 for i, ch in enumerate(source) if ch == "\n"]

    def at(self, offset: int) -> Position:
        line = bisect.bisect_right(self.starts, offset)
        return Position(offset, line, offset - self.starts[line - 1] + 1)

    def range(self, start: int, end: int) -> Range:
        return Range(self.at(start), self.at(end))


def _tokens(source: str) -> tuple[list[tuple[str, int, int, list]], list[tuple[int, int, tuple[str, ...]]]]:
    """The source's items in order, ``(kind, start, end, cite tokens)`` with ``kind`` a top-level
    terminal or ``cite``, and every ``{{`` that opens no valid citation as ``(start, error offset,
    expected)``. Reading resumes right after such a ``{{`` (a run of braces: after the run)."""
    from lark.exceptions import UnexpectedCharacters, UnexpectedInput, UnexpectedToken

    items: list[tuple[str, int, int, list]] = []
    broken: list[tuple[int, int, tuple[str, ...]]] = []
    base = 0
    while True:
        parser = _parser().parse_interactive(source[base:], start="start")
        cite: list | None = None
        try:
            for token in parser.iter_parse():
                start, end = base + token.start_pos, base + token.end_pos
                if token.type == "OPEN":
                    cite = [(token.type, start, end, token.value)]
                elif cite is not None:
                    cite.append((token.type, start, end, token.value))
                    if token.type == "CLOSE":
                        items.append(("cite", cite[0][1], end, cite))
                        cite = None
                else:
                    items.append((token.type, start, end, []))
            parser.feed_eof()
            return items, broken
        except UnexpectedInput as exc:
            if cite is None:  # the top level reads every character; a fault here is the grammar's
                raise
            if isinstance(exc, UnexpectedToken):
                at = len(source) if exc.token.type == "$END" else base + exc.token.start_pos
                expected = exc.expected
            else:
                at = base + exc.pos_in_stream if isinstance(exc, UnexpectedCharacters) else len(source)
                expected = getattr(exc, "allowed", None) or ()
            _, run_start, run_end, _ = cite[0]
            items.append(("OPEN_BROKEN", run_start, run_end, []))
            broken.append((run_start, max(at, run_end), tuple(sorted(
                _EXPECTED.get(name, name) for name in expected if name in _EXPECTED))))
            base = run_end


def _markup(source: str, cites: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Every bracketed handle outside the citations (grammar rule ``outside``, read over the text
    with each citation replaced by spaces, so a bracket may span one)."""
    if "[" not in source:
        return []
    rest = source
    for start, end in cites:
        rest = rest[:start] + " " * (end - start) + rest[end:]
    parser = _parser().parse_interactive(rest, start="outside")
    found = [(t.start_pos, t.end_pos) for t in parser.iter_parse() if t.type.startswith("MARKUP_")]
    parser.feed_eof()
    return found


def _cite(tokens: list) -> Cite:
    """A citation from its tokens (the grammar accepted them): ``OPEN`` (a run of braces, the
    citation starting at its last two), ``HANDLE``, then ``POINTER``, ``QUOTE`` (+ ``LOCATOR``) or
    nothing, ``CLOSE``."""
    values = {kind: value for kind, _, _, value in tokens}
    start = tokens[0][2] - 2
    end = tokens[-1][2]
    if "POINTER" in values:
        return Cite(start, end, values["HANDLE"], pointer=values["POINTER"][1:])
    if "QUOTE" in values:
        return Cite(start, end, values["HANDLE"], quote=values["QUOTE"][1:-1],
                    locator=(values.get("LOCATOR") or "").strip() or None)
    return Cite(start, end, values["HANDLE"])


def _reserved_diagnostic(lines: _Lines, offset: int, char: str) -> Diagnostic:
    return Diagnostic("reserved", "error", lines.range(offset, offset + 1),
                      f"{char} is drawn by the runtime", "write {{handle#/pointer}}")


@functools.lru_cache(maxsize=4096)
def parse(source: str) -> Doc:
    """``source`` as a :class:`Doc`: lexed and parsed by ``citation.lark``, numbers read outside
    every citation, every problem a :class:`Diagnostic`."""
    items, broken = _tokens(source)
    lines = _Lines(source)
    diagnostics: list[Diagnostic] = []
    segments: list[tuple[int, int, Cite | None]] = []  # (start, end, cite) or text when cite is None
    for kind, start, end, tokens in items:
        if kind == "cite":
            cite = _cite(tokens)
            if cite.start > start:  # the braces before a run's last two are text
                segments.append((start, cite.start, None))
                if cite.start - start >= 2:
                    diagnostics.append(_open_diagnostic(lines, start, start + 2, ()))
            segments.append((cite.start, cite.end, cite))
            continue
        segments.append((start, end, None))
        if kind == "RESERVED":
            diagnostics.append(_reserved_diagnostic(lines, start, source[start]))
        elif kind == "CLOSE":
            diagnostics.append(Diagnostic("close", "error", lines.range(start, end), "}} closes no citation",
                                          f"write each citation whole: {_FORMS}"))
    for start, at, expected in broken:
        diagnostics.append(_open_diagnostic(lines, start, at, expected))
    for start, end in _markup(source, [(s, e) for s, e, cite in segments if cite is not None]):
        diagnostics.append(Diagnostic(
            "markup", "error", lines.range(start, end), f"{source[start:end]} is not a citation",
            'a value shown to you as ⟦evidence 2.72 handle#/key⟧ is written {{handle#/key}}; a whole result '
            '{{handle}}'))
    nodes = _nodes(source, segments)
    diagnostics.sort(key=lambda d: (d.range.start.offset, d.code))
    return Doc(source, tuple(nodes), tuple(diagnostics))


def _open_diagnostic(lines: _Lines, start: int, at: int, expected: tuple[str, ...]) -> Diagnostic:
    shown = f"; expected {' or '.join(expected)} at {lines.at(at).line}:{lines.at(at).column}" if expected else ""
    return Diagnostic("open", "error", lines.range(start, max(at, start + 2)), f"{{{{ opens no citation{shown}",
                      f"write each citation whole: {_FORMS}", expected)


def _nodes(source: str, segments: list[tuple[int, int, Cite | None]]) -> list[Node]:
    """The segments as nodes: adjacent text merged into one run (so every run lies between two
    citations), each run split around the numbers ``NUMBER_RE`` reads in it."""
    merged: list[tuple[int, int, Cite | None]] = []
    for start, end, cite in segments:
        if cite is None and merged and merged[-1][2] is None and merged[-1][1] == start:
            merged[-1] = (merged[-1][0], end, None)
        else:
            merged.append((start, end, cite))
    out: list[Node] = []
    for start, end, cite in merged:
        if cite is not None:
            out.append(cite)
            continue
        at = start
        for m in NUMBER_RE.finditer(source, start, end):
            if m.start() > at:
                out.append(Text(at, m.start(), source[at:m.start()]))
            out.append(Number(m.start(), m.end(), m.group()))
            at = m.end()
        if end > at:
            out.append(Text(at, end, source[at:end]))
    return out


# ── print ───────────────────────────────────────────────────────────────────────────────────────


def print_text(
    doc: Doc,
    cite: Callable[[Cite], str | None],
    escape: Callable[[str], str],
    start: int = 0,
    end: int | None = None,
) -> str:
    """``doc.source[start:end]`` printed for one view: each citation that begins inside the range
    as ``cite(c)`` (``None``: its source as written, escaped), every other character through
    ``escape``. A citation reaching past ``end`` is printed whole and the range stops there."""
    end = len(doc.source) if end is None else end
    out: list[str] = []
    at = start
    for node in doc.nodes:
        if not isinstance(node, Cite) or node.start < at or node.start >= end:
            continue
        out.append(escape(doc.source[at:node.start]))
        printed = cite(node)
        out.append(escape(doc.source[node.start:node.end]) if printed is None else printed)
        at = min(node.end, end)
    out.append(escape(doc.source[at:end]))
    return "".join(out)


__all__ = [
    "Cite", "Diagnostic", "Doc", "GRAMMAR_PATH", "GRAMMAR_VERSION", "NUMBER_RE", "Number", "Position",
    "RESERVED", "Range", "Text", "parse", "print_text",
]

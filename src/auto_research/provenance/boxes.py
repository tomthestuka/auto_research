"""Value boxes: what a cited value is, decided by code from the receipt it points at.

Every value a report cites is shown in one of four boxes (CLAUDE.md §7 "Value boxes"; rulings
2026-11-24 and 2026-11-28), never chosen by the writer:

* **evidence**: a value a tool computed from data (the manifest declares the returned key
  ``measured``; an undeclared key that equals no argument of its call reads the same); its chain
  should reach a store object (:func:`store_end`, which the lineage job checks);
* **choice** (not from data): what a call was given (``{{h#/$args/x}}``), a returned key echoing an
  argument the caller wrote, a value a tool computed only from chosen inputs (its chain reaches no
  store object, and no call on it read a file: user ruling 6, 2026-11-28), the research request's
  words;
* **fixed**: a constant of the tool's code (a key declared ``constant``, an argument the manifest's
  default filled, an echo of one), a value in a coding-pipeline commit record;
* **paper**: a value attributed to a paper with its place.

:func:`box_of` reads only the receipt (its recorded roles, ``Receipt.returns``, and the arguments
the manifest's default filled, ``Receipt.defaulted``), so the decision is the same at every check
and in every view, on resume too. It judges no scope, flag or evidence rule (the citation checks
do); a whole-receipt cite holds no value and gets no box. A quote from a text the tool declares a
``log`` is refused (user ruling 1, 2026-11-28): :attr:`Boxed.refusal` says so.

No third-party package; ``provenance.bindings`` (its ``normalise``) is read lazily, since bindings
prints boxes through this module.
"""

from __future__ import annotations

import json
import os
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from auto_research.provenance.inputs import ECHO, TEXT_OUTPUTS, _pattern_segments
from auto_research.provenance.refs import (
    ARGS_POINTER,
    RefError,
    _ref_text,
    argument_source,
    argument_value,
    call_arguments,
    is_ref,
    point,
    received_arguments,
    refs_in,
    split_ref,
    typed_parameter,
)
from auto_research.provenance.store import INPUT_SOURCE, REQUEST_PRODUCER, is_evidence, not_evidence_name
from auto_research.provenance.syntax import NUMBER_RE
from auto_research.schemas.artifacts import Receipt, StoreObject


class Box(StrEnum):
    """The four boxes a cited value is shown in."""

    EVIDENCE = "evidence"
    CHOICE = "choice"
    FIXED = "fixed"
    PAPER = "paper"


@dataclass(frozen=True)
class Boxed:
    """What :func:`box_of` decided for one citation: its ``box`` (``None``: no box, a whole-receipt
    cite or a receipt that is no evidence, which the citation checks refuse by name), ``why`` in
    words, the store object an evidence value's chain reaches (``None``: it reaches none), and the
    ``refusal`` text when the citation cannot stand whatever its scope (a quote from a declared log)."""

    box: Box | None
    why: str
    store_object: StoreObject | None = None
    refusal: str | None = None


class Citation(Protocol):
    """What :func:`box_of` reads of a citation (``provenance.bindings.Binding``, ``self:`` resolved)."""

    handle: str
    quote: str | None
    pointer: str | None


#: The text outputs' roles in ``Receipt.returns`` (``$stdout``: a result's text; ``$products``: its
#: declared products' text).
STDOUT, PRODUCTS = TEXT_OUTPUTS
#: The role of a text the tool declares a log (``provenance.inputs.TEXT_ROLES``).
LOG = "log"


def _store(lookup: Any) -> Any:
    """The run's receipt store behind a lookup (view is global: a reviewer's citation of a worker's
    result is decided on the worker's receipts)."""
    return getattr(lookup, "store", lookup)


# ── roles ──────────────────────────────────────────────────────────────────────────────────────


def _pointer_segments(pointer: str) -> list[str]:
    """An RFC 6901 pointer's segments, unescaped (``""`` and ``"/"``: the whole value, none)."""
    if pointer in ("", "/"):
        return []
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer.lstrip("/").split("/")]


def role_at(returns: Mapping[str, str], pointer: str) -> str | None:
    """The recorded role of the value at ``pointer`` (``Receipt.returns``), or ``None`` when no
    pattern covers it. ``$stdout`` and ``$products`` name the text outputs. A pattern covers the value
    it names and everything under it (a ``*`` segment any key or index); the deepest covering pattern
    wins, and among equally deep ones the first segment where they differ decides, a literal beating
    ``*`` (D1: two such patterns with different roles are refused when the manifest is checked, so the
    order only ranks equal roles). A listing's ``{"": "navigation"}`` covers everything."""
    if pointer in TEXT_OUTPUTS:
        return returns.get(pointer, returns.get(""))
    target = _pointer_segments(pointer)
    best: tuple[tuple, str] | None = None
    for key, role in returns.items():
        if key in TEXT_OUTPUTS:
            continue
        segments = [] if key == "" else _pattern_segments(key)
        if segments is None or len(segments) > len(target):
            continue
        if not all(s == "*" or s == t for s, t in zip(segments, target)):
            continue
        # Deeper first; then, segment by segment, a literal (1) above a wildcard (0).
        rank = (len(segments), tuple(0 if s == "*" else 1 for s in segments))
        if best is None or rank > best[0]:
            best = (rank, role)
    return None if best is None else best[1]


def _is_args(pointer: str) -> bool:
    """Whether a pointer reads a call's arguments (``/$args…``), not what it returned."""
    return pointer == ARGS_POINTER or pointer.startswith(ARGS_POINTER + "/")


def _argument_name(pointer: str) -> str:
    """The argument a ``/$args/<name>/…`` pointer names, unescaped."""
    return pointer[len(ARGS_POINTER) + 1:].split("/", 1)[0].replace("~1", "/").replace("~0", "~")


def _echoed(role: str) -> list[str]:
    return role[len(ECHO) + 1:].split(",") if role.startswith(f"{ECHO}:") else []


# ── by value: what the call was given ─────────────────────────────────────────────────────────


def _leaves(value: Any, tokens: tuple[str, ...] = ()) -> Iterable[tuple[Any, tuple[str, ...]]]:
    """Every number, string and boolean in a value, with the keys and indices leading to it."""
    if isinstance(value, (bool, int, float, str)):
        yield value, tokens
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _leaves(item, (*tokens, str(key)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, (*tokens, str(index)))


def _key(value: Any) -> tuple | None:
    """How a leaf compares: numbers by value (sign counted, ``2 == 2.0``), strings whole after
    ``bindings.normalise``, booleans as themselves."""
    from auto_research.provenance.bindings import normalise

    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, float)):
        return ("number", float(value))
    if isinstance(value, str):
        return ("text", normalise(value, "result"))
    return None


def _arguments(store: Any, handle: str) -> dict:
    """The arguments the call recorded (``refs.call_arguments``: typed parameters with their reasons,
    references as written); ``{}`` when none are recorded."""
    try:
        args = call_arguments(store, handle)
    except (ValueError, OSError):
        return {}
    return args if isinstance(args, dict) else {}


def _given(store: Any, handle: str) -> dict[tuple, list[tuple[str, tuple[str, ...]]]]:
    """``{leaf key: [(argument, path inside it)]}`` for every leaf of every argument the call
    received (typed parameters unwrapped, ``$ref`` values resolved: ``refs.received_arguments``)."""
    try:
        received = received_arguments(store, handle)
    except (ValueError, OSError, AttributeError):
        received = {}
    held: dict[tuple, list[tuple[str, tuple[str, ...]]]] = {}
    for name, value in received.items():
        for leaf, tokens in _leaves(value):
            key = _key(leaf)
            if key is not None:
                held.setdefault(key, []).append((str(name), tokens))
    return held


def _typed(store: Any, receipt: Receipt) -> dict[tuple, set[str]]:
    """``{leaf key: argument names}`` for what the caller typed into the call: every argument it
    wrote (a manifest default is not typed), each typed parameter's value, never a value that came
    in by ``$ref`` (main's call on review C2)."""
    held: dict[tuple, set[str]] = {}

    def walk(name: str, value: Any) -> None:
        typed = typed_parameter(value)
        if typed is not None:
            value = typed[0]
        if is_ref(value):
            return
        if isinstance(value, Mapping):
            for item in value.values():
                walk(name, item)
        elif isinstance(value, list):
            for item in value:
                walk(name, item)
        elif (key := _key(value)) is not None:
            held.setdefault(key, set()).add(name)

    for name, value in _arguments(store, receipt.handle).items():
        if name not in receipt.defaulted:
            walk(str(name), value)
    return held


def _commit(receipt: Receipt) -> str:
    return f"commit {receipt.toolkit_commit[:12]}" if receipt.toolkit_commit else "an unrecorded commit"


def _tool(receipt: Receipt) -> str:
    return receipt.produced_by.rsplit(".", 1)[-1]


def _escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _argument_box(store: Any, receipt: Receipt, name: str, tokens: tuple[str, ...], depth: int) -> Boxed:
    """The box of the value at ``tokens`` inside argument ``name`` of the call: fixed when the
    manifest's default filled it, or when the call was not given it at all (the value is the tool's
    own: review C6); a choice when the caller typed it; and for a value that came in by ``$ref``,
    the box and lineage of the value it came from (main's call on review C1)."""
    args = _arguments(store, receipt.handle)
    if name in receipt.defaulted:
        return Boxed(Box.FIXED, f"the argument {name}, filled by the manifest's default at {_commit(receipt)}")
    if name not in args:
        return Boxed(Box.FIXED, f"the tool's own value for the argument {name}, which call {receipt.handle} "
                                f"was not given, at {_commit(receipt)}")
    value, rest = args[name], list(tokens)
    while True:
        typed = typed_parameter(value)
        if typed is not None:
            return Boxed(Box.CHOICE, f"the argument {name} given to call {receipt.handle}: chosen by "
                                     f"{receipt.source}: {typed[1]}")
        text = _ref_text(value)
        if text is not None:
            named, pointer = split_ref(text)
            pointer = (pointer.rstrip("/") if pointer not in ("", "/") else "") + "".join(f"/{_escape(t)}" for t in rest)
            inner = _decide(store, named, pointer, None, depth + 1) if depth < _MAX_DEPTH else Boxed(None, "")
            if inner.box is None:  # a file passed as its path, or a value that does not read
                return Boxed(Box.CHOICE, f"the argument {name} given to call {receipt.handle}, passed from {text}")
            return Boxed(inner.box, f"the argument {name}, passed from {text}: {inner.why}", inner.store_object)
        if not rest:
            break
        token = rest.pop(0)
        if isinstance(value, Mapping) and token in value:
            value = value[token]
        elif isinstance(value, list) and token.isdigit() and int(token) < len(value):
            value = value[int(token)]
        else:
            break
    return Boxed(Box.CHOICE, f"the argument {name} given to call {receipt.handle}")


def _combined(parts: list[Boxed], what: str) -> Boxed:
    """One box for a value several arguments hold: evidence only when every one is, fixed when every
    one is, a choice otherwise."""
    boxes = {part.box for part in parts}
    why = f"{what} " + "; ".join(dict.fromkeys(part.why for part in parts))
    if boxes == {Box.EVIDENCE}:
        return Boxed(Box.EVIDENCE, why, next((p.store_object for p in parts if p.store_object), None))
    if boxes == {Box.FIXED}:
        return Boxed(Box.FIXED, why)
    return Boxed(Box.CHOICE, why)


# ── the decision ──────────────────────────────────────────────────────────────────────────────

#: How deep a value is followed through the ``$ref`` arguments it came in by (receipts name earlier
#: receipts only, so a chain ends; the bound keeps a damaged record finite).
_MAX_DEPTH = 16


def box_of(lookup: Any, citation: Citation) -> Boxed:
    """The box of one citation, decided from the receipt it names (CLAUDE.md §7 "Value boxes", main's calls on the
    row 4 review; ``lookup``: the run's store, or a lookup over it):

    * a receipt carrying a flag: no box, whatever the form (a flagged receipt describes, never
      grounds or boxes);
    * ``{{h#/$args/x}}``: fixed when the manifest's default filled ``x``, else a choice (no box when
      the argument does not read);
    * a paper: paper; a coding-pipeline commit record: fixed; the research request: a choice;
    * ``{{h#/p}}`` on a toolkit result: by the role recorded at ``p`` (:func:`role_at`): measured →
      evidence, constant → fixed, an echo → the box of the argument it echoes; no role → by value:
      equal to a leaf of an argument the call received, that argument's box, else evidence. An
      argument's box: fixed when the default filled it or the call was not given it, a choice when
      the caller typed it, and for a value that came in by ``$ref`` the box and lineage of the value
      it came from; several arguments: evidence or fixed only when every one is, else a choice;
    * ``{{h "…"}}`` on a toolkit result's printed text (``$stdout``) or a declared product's text
      (``$products``): a log is refused; a quote of the JSON the runtime showed for a tool that
      printed nothing is refused (cite the value by its pointer); measured or undeclared text is
      evidence, unless the quote holds numbers and every one is what the caller typed into an
      argument (a number, or a string holding it whole): a choice;
    * ``{{h}}``, a receipt that is no evidence (a listing, a page, the shell, a brief) or a value
      that is not one leaf: no box.

    An evidence value carries the store object its chain reaches (:func:`lineage`); one whose chain
    reaches none is a choice when every call on it took only chosen inputs (user ruling 6,
    2026-11-28: "computed by <tool> from chosen inputs"), else it stays evidence with no store object
    (the lineage job refuses it)."""
    return _decide(_store(lookup), citation.handle, citation.pointer, citation.quote, 0)


def _decide(store: Any, handle: str, pointer: str | None, quote: str | None, depth: int) -> Boxed:
    receipt = store.get(handle)
    if receipt is None:
        return Boxed(None, f"{handle} is not a receipt of this run")
    if pointer is None and quote is None:
        return Boxed(None, "a whole receipt, no value")
    if receipt.flags:
        return Boxed(None, f"{handle} is marked {', '.join(receipt.flags)}: it describes what happened and "
                           "grounds nothing")
    if pointer is not None and _is_args(pointer):
        try:  # what the call was given, as the citation reads it (review F4: one that does not read has no box)
            argument_value(store, handle, pointer, given=True)
        except (RefError, ValueError, OSError) as exc:
            return Boxed(None, str(exc))
        name = _argument_name(pointer)
        if name in receipt.defaulted:
            return Boxed(Box.FIXED, f"the default of argument {name} of {_tool(receipt)} at {_commit(receipt)}")
        return Boxed(Box.CHOICE, f"given to call {handle}: {argument_source(store, handle, pointer)}")
    if receipt.kind == "paper":
        return Boxed(Box.PAPER, f"attributed to {receipt.title or handle}")
    if receipt.kind == "commit":
        return Boxed(Box.FIXED, "a record of the coding pipeline's commit")
    if receipt.source == INPUT_SOURCE:
        if receipt.produced_by == REQUEST_PRODUCER:
            return Boxed(Box.CHOICE, "from the research request")
        return Boxed(None, not_evidence_name(receipt, "a task text"))
    if not is_evidence(receipt):
        return Boxed(None, not_evidence_name(receipt, f"a {receipt.produced_by} return"))
    if quote is not None:
        return _quoted(store, receipt, quote)
    if receipt.kind != "result":
        return Boxed(None, f"{handle} is a {receipt.kind} receipt, not a result that returned values")
    return _returned(store, receipt, pointer or "", depth)


def _evidence(store: Any, receipt: Receipt, why: str) -> Boxed:
    """A value a toolkit tool computed (``why``), boxed by where its chain leads (:func:`lineage`):
    evidence with the store object it reaches; a choice when it reaches none and every call on it
    took only chosen inputs (user ruling 6, 2026-11-28: not from data); else evidence that reaches no
    store object, which the lineage job refuses."""
    led = lineage(store, receipt.handle)
    found = led.store_object
    if found is not None:
        return Boxed(Box.EVIDENCE, f"{why}; its chain reaches {found.store} {found.bucket}/{found.key}"
                                   f"@{found.version_id}", found)
    if led.only_choices:
        return Boxed(Box.CHOICE, f"computed by {_tool(receipt)} from chosen inputs ({CHOSEN_CHAIN})")
    return Boxed(Box.EVIDENCE, f"{why}; its chain reaches no store object")


def _returned(store: Any, receipt: Receipt, pointer: str, depth: int) -> Boxed:
    """A value reference into a toolkit result."""
    tool = _tool(receipt)
    role = role_at(receipt.returns, pointer)
    if role == "measured":
        return _evidence(store, receipt, f"computed by {tool}")
    if role == "constant":
        return Boxed(Box.FIXED, f"a constant of {tool} at {_commit(receipt)}")
    if role is not None and not _echoed(role):  # a role this code does not know (the manifest check refuses it)
        return Boxed(None, f"{tool} declares the role {role} for it")
    try:
        value = point(store, receipt.handle, pointer)
    except (RefError, ValueError, OSError):
        return Boxed(None, f"{receipt.handle}#{pointer} does not read")
    key = _key(value)
    if role is not None:
        # An echo: where the value sits inside each argument it echoes (the whole argument when it is
        # not one of its leaves), and that argument's box there.
        given = _given(store, receipt.handle).get(key, []) if key is not None else []
        parts = []
        for name in _echoed(role):
            tokens = next((t for n, t in given if n == name), ())
            parts.append(_argument_box(store, receipt, name, tokens, depth))
        return _combined(parts, f"{tool} returns it as an echo of")
    if key is None:
        return Boxed(None, f"{receipt.handle}#{pointer} is not one value")
    matches = _given(store, receipt.handle).get(key)
    if matches:
        return _combined([_argument_box(store, receipt, n, t, depth) for n, t in matches],
                         f"{tool} declares no role for it, and it equals")
    return _evidence(store, receipt, f"computed by {tool} (no role declared; it equals no argument of the call)")


def _rendered_json(store: Any, receipt: Receipt, quote: str) -> bool:
    """Whether a quote of a result falls in the JSON the runtime showed for a tool that printed
    nothing (``sandbox.runner.normalize_tool_raw``), not in text the tool printed."""
    from auto_research.provenance.bindings import normalise
    from auto_research.provenance.refs import CONSOLE_SEPARATOR, returned_value

    if receipt.kind != "result" or not receipt.returned_sha256:
        return False
    text = store.text(receipt.handle) or ""
    printed, _, console = text.partition(CONSOLE_SEPARATOR)
    try:
        shown = json.loads(printed)
        returned = returned_value(store, receipt.handle)
    except (ValueError, RefError, OSError):
        return False
    return shown == returned and normalise(quote, "result") not in normalise(console, "result")


def _quote_refusal(store: Any, receipt: Receipt, quote: str) -> tuple[str, str] | None:
    """``(why, refusal)`` for a quote of a toolkit result's text or a declared product's that cannot
    stand whatever its scope: from a text the tool declares a log (ruling 1), or of the values the
    tool returned, shown as text because it printed none (C2: a returned value is cited by its
    pointer); ``None`` otherwise."""
    tool = _tool(receipt)
    output = STDOUT if receipt.kind == "result" else PRODUCTS
    if role_at(receipt.returns, output) == LOG:
        # A product holds a file; the values its call returned are on the call's result receipt (F3).
        result = receipt.handle if receipt.kind == "result" else next(
            (r.handle for r in _call_results(store, receipt)), "<result>")
        return f"quoted from the log of {tool}", (
            f'{{{{{receipt.handle} "{quote}"}}}} quotes the log of {tool}, which describes the run: cite '
            f"the value the tool returned, {{{{{result}#/<key>}}}}, or name the value in a "
            "tool_request brief so a tool returns it.")
    if _rendered_json(store, receipt, quote):
        return f"quoted from the values {tool} returned, shown as text", (
            f'{{{{{receipt.handle} "{quote}"}}}} quotes the values {tool} returned, shown as text because '
            f"it printed none: cite it as {{{{{receipt.handle}#/<pointer>}}}}, the key that holds it.")
    return None


def quote_refusal(lookup: Any, citation: Citation) -> str | None:
    """Why a quote cannot stand whatever its scope (:func:`_quote_refusal`: a declared log, or the
    returned values shown as text), checked without deciding its box or walking its chain; ``None``
    for any other citation."""
    store = _store(lookup)
    receipt = store.get(citation.handle)
    if (citation.quote is None or receipt is None or receipt.kind not in ("result", "data")
            or receipt.source == INPUT_SOURCE or not is_evidence(receipt)):
        return None
    refused = _quote_refusal(store, receipt, citation.quote)
    return None if refused is None else refused[1]


def _quoted(store: Any, receipt: Receipt, quote: str) -> Boxed:
    """A quote of a toolkit result's text (``$stdout``) or of a declared product (``$products``)."""
    tool = _tool(receipt)
    if receipt.kind not in ("result", "data"):
        return Boxed(None, f"{receipt.handle} is a {receipt.kind} receipt, which holds no text to quote")
    output = STDOUT if receipt.kind == "result" else PRODUCTS
    role = role_at(receipt.returns, output)
    refused = _quote_refusal(store, receipt, quote)
    if refused is not None:
        return Boxed(None, refused[0], refusal=refused[1])
    numbers = [m.group().replace("−", "-") for m in NUMBER_RE.finditer(quote)]
    if numbers:
        typed = _typed(store, receipt)
        # A number the caller typed as a number, or as a string holding it whole (an ID typed as
        # text, review F5); never a default, never a value that came in by $ref (main's call, C2).
        matched = [typed.get(("number", float(n))) or typed.get(_key(n)) for n in numbers]
        if all(matched):
            names = ", ".join(sorted(set().union(*matched)))
            return Boxed(Box.CHOICE, f"every number in the quote is what the caller typed into {names} "
                                     f"of call {receipt.handle}")
    what = "the products" if output == PRODUCTS else "the text"
    declared = "" if role is not None else " (no role declared)"
    return _evidence(store, receipt, f"quoted from {what} of {tool}{declared}")


#: What a choice computed from choices rests on, in the words every view prints (user ruling 6).
CHOSEN_CHAIN = "every call on its chain was given only typed parameters, declared defaults or such values"


# ── lineage ────────────────────────────────────────────────────────────────────────────────────


def _reached(receipt: Receipt) -> StoreObject | None:
    """The store object a receipt's call read pinned or made, if any: its first object input, else
    its first write that is not a delete marker."""
    for item in receipt.inputs:
        if item.basis == "object" and item.object is not None:
            return item.object
    for written in receipt.writes:
        if not written.delete_marker:
            return written
    return None


def _call_results(store: Any, receipt: Receipt) -> list[Receipt]:
    """The result receipt of the call a product or figure came from (same source and call id)."""
    if not receipt.call_id:
        return []
    return [r for r in store.receipts(source=receipt.source, kind="result") if r.call_id == receipt.call_id]


def _origins(store: Any, handle: str, pointer: str, depth: int = 0) -> list[str]:
    """The receipts the argument a ``/$args/<name>`` pointer of ``handle``'s call names came from by
    ``$ref`` (none for a value typed into the call), followed through further ``$args`` references."""
    try:
        args = call_arguments(store, handle)
    except (ValueError, OSError):
        args = {}
    raw = args.get(_argument_name(pointer)) if isinstance(args, dict) else None
    found: list[str] = []
    for text in refs_in(raw):
        named, inner = split_ref(text)
        if _is_args(inner):
            if depth < 8:
                found += _origins(store, named, inner, depth + 1)
        else:
            found.append(named)
    return found


def _followed(store: Any, receipt: Receipt) -> list[str]:
    """The receipts a call's values came through: its parents, except one the call named only by
    ``$args`` references (a parameter passed on, never data: review F2), which gives way to where
    that argument itself came from by ``$ref``."""
    try:
        args = call_arguments(store, receipt.handle)
    except (ValueError, OSError):
        args = {}
    pointers: dict[str, list[str]] = {}
    for text in refs_in(args):
        named, inner = split_ref(text)
        pointers.setdefault(named, []).append(inner)
    inputs = {item.receipt for item in receipt.inputs if item.receipt}
    followed: list[str] = []
    for parent in receipt.parents:
        named = pointers.get(parent)
        if named and parent not in inputs and all(_is_args(p) for p in named):
            for inner in named:
                followed += _origins(store, parent, inner)
        else:
            followed.append(parent)
    return followed


@dataclass(frozen=True)
class Lineage:
    """Where a receipt's chain leads (:func:`lineage`): the store object it reaches (``None``: none),
    and, when it reaches none, whether every receipt on it is a call that took only chosen inputs
    (``only_choices``; ``False`` means unknown: a file, a missing or flagged receipt, a call whose
    arguments are not recorded)."""

    store_object: StoreObject | None
    only_choices: bool = False


def _recorded_arguments(store: Any, receipt: Receipt) -> dict | None:
    """The arguments the call ran with, from their blob (``args_sha256``, unchanged), or ``None`` when
    they are not on record (a receipt minted before arguments were stored, a changed blob)."""
    from auto_research.provenance.store import read_receipted

    if not receipt.args_sha256 or not store.blob_path(receipt.args_sha256).is_file():
        return None
    read = read_receipted(store.blob_path(receipt.args_sha256), receipt.args_sha256,
                          label=f"{receipt.handle} (arguments)")
    if read.data is None or read.changed:
        return None
    args = json.loads(read.data.decode("utf-8"))
    return args if isinstance(args, dict) else None


def _placed_output(receipt: Receipt, value: Any) -> bool:
    """Whether an argument value is where the runtime placed the call's output: its own folder
    ``<workdir>/products/<fn>/<call id>`` or a file in it (``provenance.calls``), never an input."""
    if not isinstance(value, str) or not receipt.call_id:
        return False
    parts = value.split("/")
    return any(part == receipt.call_id and i >= 2 and parts[i - 2] == "products" for i, part in enumerate(parts))


def _chosen(value: Any) -> bool:
    """Whether an argument value as the caller wrote it is a choice for the walk (user ruling 6): a
    typed parameter (``{"value", "reason"}``), a ``$ref`` (the walk visits the receipt of a returned
    value, and for ``h#/$args/x`` where that argument came from; the input validator admits
    ``h#/$args/x`` only for an argument typed with its reason or passed by reference), or a list or
    object holding only those."""
    if typed_parameter(value) is not None or is_ref(value):
        return True
    if isinstance(value, list):
        return all(_chosen(item) for item in value)
    if isinstance(value, Mapping):
        return all(_chosen(item) for item in value.values())
    return False


def _linked_file(receipt: Receipt, value: Any) -> bool:
    """Whether an argument value names files the call read whose bytes a receipt of the run holds
    (``inputs[].receipt``: the walk follows it like a ``$ref``, main's call on review F4), as written
    (the unit's own spelling) or relative to its working folder; a list of such names too."""
    if isinstance(value, list):
        return bool(value) and all(_linked_file(receipt, item) for item in value)
    if not isinstance(value, str) or not value:
        return False
    name = os.path.normpath(value)
    linked = [str(item.path) for item in receipt.inputs if item.receipt and item.path is not None]
    return any(path == name or (not os.path.isabs(name) and path.endswith("/" + name)) for path in linked)


def _chosen_only(store: Any, receipt: Receipt) -> bool:
    """Whether one receipt on a chain is a call that took only chosen inputs (user ruling 6,
    2026-11-28: "every input of its call is a typed parameter, a declared default, or a ``$ref`` to
    such a value; no store read, no file"): an unflagged toolkit result whose call read no store object
    and wrote none, every file it read one whose bytes a receipt of the run holds (followed like a
    ``$ref``: its lineage is its origin's, main's call on review F4; an untracked file is unknown), its
    arguments on record and each one a typed parameter, filled by the manifest's default, a ``$ref``
    (the walk visits its receipt; one through ``$args`` its origin), the name of such a linked file, or
    the output folder the runtime placed; any other setting, path or record typed as written is no
    choice (it names what the tool reads); a product or figure of such a call (the walk visits its
    call's result)."""
    if (receipt.flags or receipt.writes or receipt.source == INPUT_SOURCE
            or any(item.receipt is None for item in receipt.inputs)
            or receipt.kind not in ("result", "data", "figure") or not is_evidence(receipt)):
        return False
    if receipt.kind != "result":
        return bool(_call_results(store, receipt))
    args = _recorded_arguments(store, receipt)
    if args is None:
        return False
    return all(name in receipt.defaulted or _chosen(value) or _placed_output(receipt, value)
               or _linked_file(receipt, value) for name, value in args.items())


def lineage(lookup: Any, handle: str) -> Lineage:
    """Where ``handle``'s chain leads. Breadth first over the run's whole store (view is global): a
    receipt ends the walk when its call read a store object pinned (an input of basis ``object``) or
    made one (a write that is not a delete marker); otherwise the walk follows its parents (``$ref``
    receipts and the receipts its inputs' bytes came from), except a parent the call named only
    through ``{"$ref": "h#/$args/…"}`` (a parameter passed on: the walk follows where that argument
    came from instead), every ``inputs[].receipt`` (already among the parents for every receipt
    ``ReceiptStore.mint`` writes; kept for a record that lacks them), and from a product or figure
    its call's result receipt (same source and call id), which holds the call's writes. A visited set
    stops cycles. No catalog query. Reaching no store object, the chain is ``only_choices`` when every
    receipt the walk visited took only chosen inputs (:func:`_chosen_only`)."""
    store = _store(lookup)
    seen: set[str] = set()
    queue: deque[str] = deque([handle])
    only = True
    while queue:
        current = queue.popleft()
        if current in seen:
            continue
        seen.add(current)
        receipt = store.get(current)
        if receipt is None:
            only = False
            continue
        found = _reached(receipt)
        if found is not None:
            return Lineage(found)
        only = only and _chosen_only(store, receipt)
        queue.extend(_followed(store, receipt))
        queue.extend(item.receipt for item in receipt.inputs if item.receipt)
        if receipt.kind in ("data", "figure"):
            queue.extend(r.handle for r in _call_results(store, receipt))
    return Lineage(None, only)


def store_end(lookup: Any, handle: str) -> StoreObject | None:
    """The store object ``handle``'s chain reaches, or ``None`` (:func:`lineage`)."""
    return lineage(lookup, handle).store_object


# ── provenance: every step a receipt rests on, for a reader ────────────────────────────────────


@dataclass(frozen=True)
class Source:
    """One thing a step's call took: a value of an earlier result (``ref``; ``key`` the reference as
    written, ``h#/pointer``), an argument passed on from where it came (``args``; ``key`` the reference
    as written, ``target`` the argument's origin), a file (``file``; ``key`` its name, ``target`` the receipt holding its bytes or
    ``None``), a store object it read (``object``; ``target`` its :func:`object_key`), the call that
    made a product or figure (``call``), or another parent (``parent``)."""

    kind: str
    key: str | None
    target: str | None


@dataclass(frozen=True)
class Step:
    """One step of a provenance (:func:`provenance`): a receipt with what its call took and what it
    made beside it, or a store object (the data's origin), or a handle no receipt holds."""

    handle: str | None
    receipt: Receipt | None = None
    store_object: StoreObject | None = None
    sources: tuple[Source, ...] = ()
    made: tuple[Receipt, ...] = ()


def object_key(item: StoreObject) -> str:
    """A store object version's identity in a provenance."""
    return f"{item.store}:{item.bucket}/{item.key}@{item.version_id}"


def _step_sources(store: Any, receipt: Receipt,
                  results: Mapping[tuple[str, str], list[Receipt]]) -> tuple[list[Source], dict[str, StoreObject]]:
    """What one receipt's call took, over the edges :func:`lineage` walks (its ``$ref`` values, an
    argument passed on by ``$args`` through to its origin, the files and store objects it read, the
    call of a product or figure, any other parent), and the store objects among them."""
    sources: list[Source] = []
    objects: dict[str, StoreObject] = {}
    covered: set[str] = set()

    def add(source: Source) -> None:
        if source not in sources:
            sources.append(source)
        if source.target and source.kind != "object":
            covered.add(source.target)

    if receipt.kind != "result" and receipt.call_id:
        for result in results.get((receipt.source, receipt.call_id), ()):
            if result.kind == "result":
                add(Source("call", None, result.handle))
    for text in refs_in(_recorded_arguments(store, receipt) or {}):
        named, inner = split_ref(text)
        if _is_args(inner):
            covered.add(named)
            origins = _origins(store, named, inner)
            for origin in origins:
                add(Source("args", text.strip(), origin))
            if not origins:  # a value typed into ``named``'s call: the reference is still named
                add(Source("args", text.strip(), None))
        else:
            add(Source("ref", text.strip(), named))
    for item in receipt.inputs:
        if item.object is not None:
            objects[object_key(item.object)] = item.object
            add(Source("object", None, object_key(item.object)))
            if item.receipt:
                add(Source("parent", None, item.receipt))
        else:
            add(Source("file", os.path.basename(str(item.path)), item.receipt))
    for parent in receipt.parents:
        if parent not in covered:
            add(Source("parent", None, parent))
    return sources, objects


def provenance(lookup: Any, handle: str) -> list[Step]:
    """Every step ``handle`` rests on, most recent first (user ruling 2026-12-02): breadth first over
    the run's whole store along the edges :func:`lineage` walks, never stopping at the first store
    object, so every earlier receipt it depended on is named; each receipt step with what its call
    took and made (receipts of the same call); then the store objects reached, the data's origins.
    Receipt steps are ordered newest first by their place in the store (minting order, never the
    clock), ``handle`` first."""
    store = _store(lookup)
    every = store.receipts()
    order = {r.handle: i for i, r in enumerate(every)}
    by_call: dict[tuple[str, str], list[Receipt]] = {}
    for r in every:
        if r.call_id:
            by_call.setdefault((r.source, r.call_id), []).append(r)
    steps: dict[str, Step] = {}
    objects: dict[str, StoreObject] = {}
    queue: deque[str] = deque([handle])
    while queue:
        current = queue.popleft()
        if current in steps:
            continue
        receipt = store.get(current)
        if receipt is None:
            steps[current] = Step(current)
            continue
        sources, reached = _step_sources(store, receipt, by_call)
        objects.update(reached)
        made = tuple(r for r in by_call.get((receipt.source, receipt.call_id), ())
                     if receipt.kind == "result" and r.handle != receipt.handle and r.kind != "result")
        steps[current] = Step(current, receipt, sources=tuple(sources), made=made)
        queue.extend(s.target for s in sources if s.target and s.kind != "object")
    first = steps.pop(handle)
    rest = sorted(steps.values(), key=lambda s: (s.receipt is None, -order.get(s.handle or "", -1)))
    return [first, *rest, *(Step(None, store_object=item) for item in objects.values())]


__all__ = ["Box", "Boxed", "CHOSEN_CHAIN", "Citation", "LOG", "Lineage", "PRODUCTS", "STDOUT", "Source", "Step",
           "box_of", "lineage", "object_key", "provenance", "quote_refusal", "role_at", "store_end"]

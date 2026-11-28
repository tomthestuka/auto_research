"""Value boxes, row 4: the box decision (``provenance.boxes.box_of``) and the lineage walk
(``provenance.boxes.store_end``), on receipts minted through production (``guard.receipts``).

Every receipt a box is decided on is minted by ``guard_toolkit_call`` (the one call path of a toolkit
tool), over a backend with no provider code whose manifest declares the roles under test. Outside the
code under test sits the data store: in the quick tier its records are a stand-in that records each
pinned ``record`` argument as read and what the tool says it wrote (``_StoreRecords``, after
``tests/test_guard_tool_wrapper.py``'s ``_Records``); the slow tier drives the CI pipeline's real
throwaway store (``store.ci.throwaway``: versitygw and Postgres, the bracket reading the store's own
version listing and access log)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.toolkit import RECORDED_COMMIT

UNIT = "unit_a"
TOOLKIT = "research_toolkit"


# ── production pieces and the stand-ins outside them ───────────────────────────────────────────


class _Cite:
    """A citation as ``provenance.bindings.bind_cite`` hands it on (``self:`` resolved)."""

    def __init__(self, text: str) -> None:
        from auto_research.provenance.bindings import bind_cite
        from auto_research.provenance.syntax import parse

        (cite,) = parse(text).cites
        binding = bind_cite(cite, UNIT)
        self.handle, self.pointer, self.quote = binding.handle, binding.pointer, binding.quote


def _object(record: dict) -> Any:
    from auto_research.schemas.artifacts import StoreObject

    sha = hashlib.sha256(f"{record['bucket']}/{record['key']}@{record['version_id']}".encode()).hexdigest()
    return StoreObject(store=record["store"], bucket=record["bucket"], key=record["key"],
                       version_id=record["version_id"], size=10, sha256=sha)


class _StoreRecords:
    """The unit's view of a store's records (``store.records.StoreRecords``), standing in for the
    store's servers: its bracket records each pinned record argument the call was handed as read
    (``given``), and the versions the tool wrote (``wrote``, filled by the backend's run) as written."""

    stores: dict = {}

    def __init__(self) -> None:
        self.wrote: list[dict] = []

    def bracket(self, declared, given):
        from auto_research.schemas.artifacts import InputFile
        from auto_research.store.records import CallIO

        @contextlib.asynccontextmanager
        async def window():
            io = CallIO()
            for record in given:
                obj = _object(record)
                io.reads.append(InputFile(object=obj, sha256=obj.sha256, basis="object"))
            yield io
            io.writes = [_object(w).model_copy(update={"delete_marker": bool(w.get("delete"))})
                         for w in self.wrote]
            self.wrote = []

        return window()

    def version_problem(self, name, record):
        return None  # every version a call names is in the store

    def stamp_flags(self, *args):
        return []


#: The manifest every tool of the backend takes: a record, a path, data, two parameters and a string
#: parameter with declared defaults, a setting with one, an output folder.
MANIFEST = {"type": "object", "properties": {
    "src": {"kind": "record", "type": "object"},
    "csv_path": {"kind": "path", "type": "string"},
    "ratios": {"kind": "data", "type": "array"},
    "threshold": {"kind": "parameter", "type": "number", "default": 1.0},
    "scale": {"kind": "parameter", "type": "number", "default": 0.5},
    "mode": {"kind": "setting", "type": "string", "default": "fast"},
    "label": {"kind": "parameter", "type": "string", "default": "none"},
    "out_dir": {"kind": "output", "shape": "folder", "type": "string"},
}}

#: The roles of ``fit``: depth and wildcard precedence, echoes of one and of two arguments, a constant,
#: the text outputs.
FIT_ROLES = {
    "$stdout": "measured", "$products": "log",
    "/fit": "measured", "/fit/norm": "constant",
    "/rows/*": "measured", "/rows/*/store": "constant",
    "/threshold": {"role": "echo", "of": "threshold"},
    "/band": {"role": "echo", "of": ["threshold", "mode"]},
}


class _Backend:
    """An execution backend with no provider code: ``returns`` per tool name (the manifest's roles);
    ``answers`` per tool name, a function of the call giving what the tool returns (``products``: files
    to write in the call's folder, ``writes``: store versions the tool writes, ``stdout``: its print)."""

    def __init__(self, records: _StoreRecords | None = None) -> None:
        self.records = records
        self.returns: dict[str, Any] = {}
        self.answers: dict[str, Any] = {}

    def tool_entry(self, name):
        from auto_research.guard.inputs import ToolEntry

        return ToolEntry(producer=f"{TOOLKIT}.pkg.{name}", schema=MANIFEST, module="pkg.lib", fn=name,
                         writes=("db",), returns=self.returns.get(name))

    def refused(self, entry, arguments):
        return None

    async def shell_environment(self):
        return None, None

    async def route(self, entry, args):
        return None, None, False

    async def run(self, call):
        answer = dict(self.answers[call.entry.fn](call.sent))
        files = answer.pop("files", {})
        if self.records is not None:
            self.records.wrote = answer.pop("writes", [])
        products = []
        for name, text in files.items():
            path = Path(call.sent["out_dir"]) / name
            path.write_text(text, encoding="utf-8")
            products.append({"path": str(path), "caption": name})
        return {"exit_code": 0, "stdout": answer.pop("stdout", "done"), **answer,
                **({"products": products} if products else {})}

    async def stamps(self, entry, ran):
        from auto_research.guard.receipts import Stamps

        return Stamps(env=None, env_default=True, commit=RECORDED_COMMIT, environment=None)

    def finish(self, call, raw, figures, exit_code, elapsed):
        from auto_research.guard.receipts import Finish

        return Finish(prefix="", suffix="", result=None)


class _Unit:
    """One unit calling the backend through ``guard_toolkit_call``, its opener reading its folder."""

    def __init__(self, tmp_path: Path, records: Any = None) -> None:
        from auto_research.guard.inputs import Scope
        from auto_research.provenance import ReceiptStore
        from tests.fixtures.reach import opener_for

        self.cwd = tmp_path / UNIT
        self.cwd.mkdir(exist_ok=True)
        self.store = ReceiptStore(tmp_path / "receipts")
        self.records = _StoreRecords() if records is None else records
        self.backend = _Backend(self.records if isinstance(self.records, _StoreRecords) else None)
        self.scope = Scope(store=self.store, source=UNIT, cwd=self.cwd, records=self.records,
                           opener=opener_for(tmp_path))

    def call(self, name: str, arguments: dict) -> Any:
        """The call's result receipt (the call must succeed)."""
        from auto_research.guard.receipts import guard_toolkit_call

        before = {r.handle for r in self.store.receipts(source=UNIT, kind="result")}
        out = asyncio.run(guard_toolkit_call(self.backend, name, {"out_dir": "x", **arguments}, self.scope))
        assert not out.is_error, out.text
        (result,) = [r for r in self.store.receipts(source=UNIT, kind="result") if r.handle not in before]
        return result

    def products(self, result: Any) -> list[Any]:
        return [r for r in self.store.receipts(source=UNIT, kind="data") if r.call_id == result.call_id]

    def box(self, text: str) -> Any:
        from auto_research.provenance.boxes import box_of

        return box_of(self.store, _Cite(text))


@pytest.fixture
def unit(tmp_path):
    from tests.fixtures.reach import close_openers

    try:
        yield _Unit(tmp_path)
    finally:
        close_openers()


RECORD = {"store": "db", "bucket": "raw", "key": "obs/0100/evt.fits", "version_id": "v3"}


def _fit(sent: dict) -> dict:
    return {"stdout": f"kT = 1.23 at threshold {sent['threshold']}",
            "fit": {"kT": 1.23, "norm": 4.5}, "rows": [{"n": 7, "store": "db"}, {"n": 9, "store": "db"}],
            "threshold": sent["threshold"], "band": [sent["threshold"], sent["mode"]],
            "files": {"fit.log": "chi2 = 3.21\nkT = 1.23\n"}}


# ── the box of each value: declared roles ──────────────────────────────────────────────────────


def test_each_declared_role_decides_its_box_with_depth_and_wildcard_precedence(unit):
    """Measured → evidence, constant → fixed; the deepest covering pattern wins (``/fit/norm`` under
    ``/fit``, ``/rows/*/store`` under ``/rows/*``); a ``*`` segment covers any index."""
    from auto_research.provenance.boxes import Box

    unit.backend.returns["fit"], unit.backend.answers["fit"] = FIT_ROLES, _fit
    h = unit.call("fit", {"src": RECORD}).handle

    assert unit.box(f"{{{{{h}#/fit/kT}}}}").box is Box.EVIDENCE
    assert unit.box(f"{{{{{h}#/fit/norm}}}}").box is Box.FIXED
    assert unit.box(f"{{{{{h}#/rows/1/n}}}}").box is Box.EVIDENCE
    assert unit.box(f"{{{{{h}#/rows/1/store}}}}").box is Box.FIXED
    assert unit.box(f"{{{{{h}#/rows/0/store}}}}").box is Box.FIXED
    assert "constant of fit at commit 0123456789ab" in unit.box(f"{{{{{h}#/fit/norm}}}}").why


def test_an_echo_is_fixed_when_the_default_filled_every_argument_it_echoes_else_a_choice(unit):
    """``/threshold`` echoes one argument, ``/band`` two: a call that left both out reads both fixed;
    a call that typed the threshold reads both choices (one echoed argument the caller chose is
    enough); typing only the setting makes ``/band`` a choice and keeps ``/threshold`` fixed."""
    from auto_research.provenance.boxes import Box

    unit.backend.returns["fit"], unit.backend.answers["fit"] = FIT_ROLES, _fit
    defaulted = unit.call("fit", {"src": RECORD}).handle
    typed = unit.call("fit", {"src": RECORD, "threshold": {"value": 2.0, "reason": "the brief's cut"}}).handle
    setting = unit.call("fit", {"src": RECORD, "mode": "slow"}).handle

    boxes = {h: (unit.box(f"{{{{{h}#/threshold}}}}").box, unit.box(f"{{{{{h}#/band/0}}}}").box)
             for h in (defaulted, typed, setting)}
    assert boxes == {defaulted: (Box.FIXED, Box.FIXED), typed: (Box.CHOICE, Box.CHOICE),
                     setting: (Box.FIXED, Box.CHOICE)}
    assert "filled by the manifest's default at commit 0123456789ab" in unit.box(f"{{{{{defaulted}#/threshold}}}}").why


def test_an_argument_cited_by_args_is_fixed_when_defaulted_else_a_choice_with_its_reason(unit):
    """``{{h#/$args/x}}``: an argument the manifest's default filled (a parameter or a setting) is
    fixed; one the caller typed is a choice, its reason in the why; one passed by ``$ref`` a choice."""
    from auto_research.provenance.boxes import Box

    unit.backend.returns["fit"], unit.backend.answers["fit"] = FIT_ROLES, _fit
    first = unit.call("fit", {"src": RECORD}).handle
    second = unit.call("fit", {"src": RECORD, "threshold": {"value": 2.0, "reason": "the brief's cut"},
                               "ratios": {"$ref": f"{first}#/rows"}}).handle

    assert unit.box(f"{{{{{first}#/$args/threshold}}}}").box is Box.FIXED
    assert unit.box(f"{{{{{first}#/$args/mode}}}}").box is Box.FIXED
    chosen = unit.box(f"{{{{{second}#/$args/threshold}}}}")
    assert chosen.box is Box.CHOICE and "the brief's cut" in chosen.why
    passed = unit.box(f"{{{{{second}#/$args/ratios/0/n}}}}")
    assert passed.box is Box.CHOICE and f"passed from {first}#/rows" in passed.why
    assert unit.box(f"{{{{{second}#/$args/src/key}}}}").box is Box.CHOICE


# ── the box of each value: no role declared, by value ─────────────────────────────────────────


def _echoing(sent: dict) -> dict:
    return {"x": 2.5, "neg": -2.5, "th": 0.5, "mode": "fast", "y": 8.5, "label": sent["label"],
            "near": "0100 ", "other": "0101", "flag": True, "ratio": sent["ratios"][0]["n"],
            "nested": {"a": 8.5}}


def test_an_undeclared_value_equal_to_an_argument_takes_that_arguments_box_else_evidence(unit):
    """A tool declaring no roles: a returned number equal to a typed parameter is a choice (sign
    counted: ``-2.5`` is not ``2.5``), one equal to a defaulted argument (a parameter's, a setting's)
    is fixed, a value that came in by ``$ref`` takes the box and lineage of the value it came from
    (here a measured one: evidence; main's call on review C1), a string equal to a
    string argument whole (after normalising) a choice, a value passed in by ``$ref`` a choice, and
    any other value evidence; a boolean equal to no argument is evidence."""
    from auto_research.provenance.boxes import Box

    unit.backend.answers["make"] = _echoing
    unit.backend.returns["fit"], unit.backend.answers["fit"] = FIT_ROLES, _fit
    fitted = unit.call("fit", {"src": RECORD}).handle
    h = unit.call("make", {"src": RECORD, "threshold": {"value": 2.5, "reason": "r"},
                           "label": {"value": "0100", "reason": "the ObsID"},
                           "ratios": {"$ref": f"{fitted}#/rows"}}).handle

    got = {key: unit.box(f"{{{{{h}#/{key}}}}}").box
           for key in ("x", "neg", "th", "mode", "y", "label", "near", "other", "flag", "ratio")}
    assert got == {"x": Box.CHOICE, "neg": Box.EVIDENCE, "th": Box.FIXED, "mode": Box.FIXED, "y": Box.EVIDENCE,
                   "label": Box.CHOICE, "near": Box.CHOICE, "other": Box.EVIDENCE, "flag": Box.EVIDENCE,
                   "ratio": Box.EVIDENCE}
    assert "the argument threshold given to call" in unit.box(f"{{{{{h}#/x}}}}").why
    assert unit.box(f"{{{{{h}#/ratio}}}}").store_object.key == RECORD["key"]
    # A boolean is no number: ``true`` is not the defaulted threshold 1.0, while the number 1 is.
    unit.backend.answers["flags"] = lambda sent: {"flag": True, "one": 1}
    flags = unit.call("flags", {"src": RECORD}).handle
    assert (unit.box(f"{{{{{flags}#/flag}}}}").box, unit.box(f"{{{{{flags}#/one}}}}").box) == (Box.EVIDENCE, Box.FIXED)
    assert unit.box(f"{{{{{h}#/fit}}}}").box is None  # a key it did not return reads nothing
    assert unit.box(f"{{{{{h}#/nested}}}}").box is None  # an object is not one value
    assert unit.box("{{ghost:r1#/x}}").why == "ghost:r1 is not a receipt of this run"


# ── quotes ─────────────────────────────────────────────────────────────────────────────────────


def test_a_quote_takes_the_role_declared_for_its_text_and_a_log_is_refused(unit):
    """A quote of the result's text (``$stdout`` measured) is evidence, demoted when every number in it
    is one the call was given; a quote of a product whose text is declared a log is refused (user
    ruling 1, 2026-11-28), with the action to take; a quote holding no number keeps its role."""
    from auto_research.provenance.boxes import Box

    unit.backend.returns["fit"], unit.backend.answers["fit"] = FIT_ROLES, _fit
    result = unit.call("fit", {"src": RECORD})
    (product,) = unit.products(result)
    h, p = result.handle, product.handle

    assert unit.box(f'{{{{{h} "kT = 1.23"}}}}').box is Box.EVIDENCE
    assert unit.box(f'{{{{{h} "kT = 1.23 at threshold 1.0"}}}}').box is Box.EVIDENCE  # one measured number
    # A default is no number the caller typed (main's call on review C2): the quote stays evidence.
    assert unit.box(f'{{{{{h} "threshold 1.0"}}}}').box is Box.EVIDENCE
    assert unit.box(f'{{{{{h} "kT"}}}}').box is Box.EVIDENCE
    refused = unit.box(f'{{{{{p} "chi2 = 3.21"}}}}')
    assert refused.box is None and refused.refusal is not None
    assert refused.refusal.startswith(f'{{{{{p} "chi2 = 3.21"}}}} quotes the log of fit')
    # The values the call returned are on its result receipt, never on its product (a file).
    assert f"{{{{{h}#/<key>}}}}" in refused.refusal and "tool_request" in refused.refusal
    assert unit.box(f'{{{{{h} "kT = 1.23"}}}}').store_object.key == RECORD["key"]
    assert unit.box(f'{{{{{h} "kT = 1.23"}}}}').refusal is None
    # A product holds a file, not returned values: a pointer into it gets no box, whatever the roles say.
    assert unit.box(f"{{{{{p}#/fit/kT}}}}").box is None


def test_a_products_text_declared_measured_and_an_undeclared_text_are_evidence(unit):
    """``$products`` measured: a product's quote is evidence; a tool declaring no roles: its result's
    and its product's quotes are evidence, demoted to a choice when every number was typed."""
    from auto_research.provenance.boxes import Box

    unit.backend.returns["fit"] = {**FIT_ROLES, "$products": "measured"}
    unit.backend.answers["fit"] = unit.backend.answers["plain"] = _fit
    (measured,) = unit.products(unit.call("fit", {"src": RECORD}))
    plain = unit.call("plain", {"src": RECORD, "threshold": {"value": 3.0, "reason": "r"}})
    (plain_product,) = unit.products(plain)

    assert unit.box(f'{{{{{measured.handle} "chi2 = 3.21"}}}}').box is Box.EVIDENCE
    assert unit.box(f'{{{{{plain.handle} "kT = 1.23"}}}}').box is Box.EVIDENCE
    assert unit.box(f'{{{{{plain.handle} "threshold 3.0"}}}}').box is Box.CHOICE
    assert unit.box(f'{{{{{plain_product.handle} "chi2 = 3.21"}}}}').box is Box.EVIDENCE


def test_a_quote_of_a_results_text_declared_a_log_is_refused_naming_the_result(unit):
    """``$stdout: log`` on a result: its quote is refused, naming the value to cite on that result; the
    keys it returns keep their roles."""
    from auto_research.provenance.boxes import Box

    unit.backend.returns["logged"] = {"$stdout": "log", "/value": "measured"}
    unit.backend.answers["logged"] = lambda sent: {"stdout": "kT = 1.23", "value": 1.23}
    logged = unit.call("logged", {"src": RECORD}).handle

    refused = unit.box(f'{{{{{logged} "kT = 1.23"}}}}')
    assert refused.box is None and f"{{{{{logged}#/<key>}}}}" in refused.refusal
    assert unit.box(f"{{{{{logged}#/value}}}}").box is Box.EVIDENCE


def test_a_text_only_tool_keeps_its_arguments_so_its_quotes_and_args_take_their_boxes(unit):
    """A tool that prints text and returns no keys (review F1): its call's arguments are kept, so a
    quote whose numbers it was given reads as their box and ``{{h#/$args/x}}`` reads."""
    from auto_research.provenance.boxes import Box

    unit.backend.answers["say"] = lambda sent: {"stdout": f"threshold {sent['threshold']} applied, offset −3.5"}
    unit.backend.answers["note"] = lambda sent: {"files": {"note.txt": f"threshold {sent['threshold']}\n"}}
    said = unit.call("say", {"src": RECORD, "threshold": {"value": 2.0, "reason": "the brief's cut"}}).handle
    (noted,) = unit.products(unit.call("note", {"threshold": {"value": 2.0, "reason": "r"}}))

    assert unit.box(f'{{{{{said} "offset −3.5"}}}}').box is Box.EVIDENCE
    assert unit.box(f"{{{{{said}#/$args/threshold}}}}").box is Box.CHOICE
    assert unit.box(f'{{{{{said} "threshold 2.0"}}}}').box is Box.CHOICE
    assert unit.box(f'{{{{{noted.handle} "threshold 2.0"}}}}').box is Box.CHOICE


def test_a_quoted_number_a_call_was_given_with_its_sign_or_as_text_takes_that_arguments_box(unit):
    """A quote's numbers compare with the call's arguments by value, sign counted (U+2212 reads as a
    minus), and with a string argument holding the number whole (an ID typed as text, review F5)."""
    from auto_research.provenance.boxes import Box

    unit.backend.answers["say"] = lambda sent: {
        "stdout": f"ObsID {sent['label']} at offset {sent['threshold']}".replace("-", "−"), "value": 3.0}
    h = unit.call("say", {"label": {"value": "02008401", "reason": "the request's ObsID"},
                          "threshold": {"value": -2.5, "reason": "r"}}).handle

    assert unit.box(f'{{{{{h} "ObsID 02008401"}}}}').box is Box.CHOICE
    assert unit.box(f'{{{{{h} "offset −2.5"}}}}').box is Box.CHOICE
    assert unit.box(f'{{{{{h} "ObsID 02008401 at offset −2.5"}}}}').box is Box.CHOICE


def test_an_echo_of_a_value_passed_by_ref_takes_the_box_and_lineage_of_its_source(unit):
    """Main's call on review C1: ``/threshold`` echoes the argument; passed by ``$ref`` from a measured
    value it reads evidence with that value's store object, from a constant fixed; an echo of an
    argument the call was not given at all (no manifest default) is the tool's own value: fixed
    (review C6)."""
    from auto_research.provenance.boxes import Box

    unit.backend.returns["fit"], unit.backend.answers["fit"] = FIT_ROLES, _fit
    unit.backend.returns["echo"] = {"/threshold": {"role": "echo", "of": "threshold"},
                                    "/path": {"role": "echo", "of": "csv_path"}}
    unit.backend.answers["echo"] = lambda sent: {"threshold": sent["threshold"], "path": "default.csv"}
    fitted = unit.call("fit", {"src": RECORD}).handle
    measured = unit.call("echo", {"threshold": {"$ref": f"{fitted}#/fit/kT"}}).handle
    constant = unit.call("echo", {"threshold": {"$ref": f"{fitted}#/fit/norm"}}).handle

    boxed = unit.box(f"{{{{{measured}#/threshold}}}}")
    assert boxed.box is Box.EVIDENCE and boxed.store_object.key == RECORD["key"]
    assert f"passed from {fitted}#/fit/kT" in boxed.why
    assert unit.box(f"{{{{{constant}#/threshold}}}}").box is Box.FIXED
    assert unit.box(f"{{{{{measured}#/path}}}}").box is Box.FIXED
    # An echo of one leaf of a container passed by $ref takes that leaf's box (/rows/1/n measured);
    # an echo of two arguments is evidence only when both are (a typed threshold makes it a choice).
    unit.backend.returns["pick"] = {"/n": {"role": "echo", "of": "ratios"},
                                    "/both": {"role": "echo", "of": ["ratios", "threshold"]}}
    unit.backend.answers["pick"] = lambda sent: {"n": sent["ratios"][1]["n"], "both": sent["ratios"][1]["n"]}
    picked = unit.call("pick", {"ratios": {"$ref": f"{fitted}#/rows"}}).handle
    mixed = unit.call("pick", {"ratios": {"$ref": f"{fitted}#/rows"},
                               "threshold": {"value": 9.0, "reason": "r"}}).handle
    assert unit.box(f"{{{{{picked}#/n}}}}").box is Box.EVIDENCE
    assert unit.box(f"{{{{{mixed}#/both}}}}").box is Box.CHOICE


def test_a_quote_of_the_values_a_silent_tool_returned_is_refused_and_a_ref_value_is_not_typed(unit):
    """Main's call on review C2/C5: a tool that prints nothing has its returned keys shown as JSON; a
    quote of that text is refused, naming the pointer form; a quote's numbers are demoted only when
    the caller typed them, never when they came in by ``$ref``."""
    from auto_research.provenance.boxes import Box

    unit.backend.returns["fit"], unit.backend.answers["fit"] = FIT_ROLES, _fit
    unit.backend.answers["silent"] = lambda sent: {"stdout": "", "store": "db-7", "value": 7.5}
    unit.backend.answers["say"] = lambda sent: {"stdout": f"kT {sent['threshold']}", "value": 1.0}
    unit.backend.answers["number"] = lambda sent: {"stdout": "1.5", "value": 2.0}
    silent = unit.call("silent", {"src": RECORD}).handle
    fitted = unit.call("fit", {"src": RECORD}).handle
    passed = unit.call("say", {"threshold": {"$ref": f"{fitted}#/fit/kT"}}).handle

    refused = unit.box(f'{{{{{silent} "db-7"}}}}')
    assert refused.box is None and refused.refusal is not None
    assert f"cite it as {{{{{silent}#/<pointer>}}}}" in refused.refusal
    assert unit.box(f"{{{{{silent}#/value}}}}").box is Box.EVIDENCE
    assert unit.box(f'{{{{{passed} "kT 1.23"}}}}').box is Box.EVIDENCE
    # A printed text that reads as JSON is the tool's own text, unless it is the rendering of its returns.
    printed = unit.call("number", {"src": RECORD}).handle
    assert unit.box(f'{{{{{printed} "1.5"}}}}').box is Box.EVIDENCE


def test_a_flagged_receipt_takes_no_box_its_arguments_included(unit):
    """Main's call on the row 4 review: a flagged receipt describes, never grounds or boxes, so a call
    that failed gives no box to what it returned nor to what it was given."""
    unit.backend.answers["broken"] = lambda sent: {"exit_code": 1, "stderr": "no rows", "value": 2.0}
    from auto_research.guard.receipts import guard_toolkit_call

    out = asyncio.run(guard_toolkit_call(unit.backend, "broken", {"out_dir": "x", "threshold": {"value": 2.0, "reason": "r"}},
                                         unit.scope))
    assert out.is_error
    (failed,) = unit.store.receipts(source=UNIT, kind="result")
    assert failed.flags == ["failed"]
    for text in (f"{{{{{failed.handle}#/value}}}}", f"{{{{{failed.handle}#/$args/threshold}}}}",
                 f'{{{{{failed.handle} "no rows"}}}}'):
        boxed = unit.box(text)
        assert boxed.box is None and "marked failed" in boxed.why, text


# ── receipts that are not toolkit results ─────────────────────────────────────────────────────


def test_a_paper_a_commit_and_the_request_take_their_boxes_and_records_take_none(unit, tmp_path):
    """A paper's attributed value is paper; a commit record's value fixed; the request's words a choice
    (user ruling 2, 2026-11-28); a whole-receipt cite, a listing's value, a web page and a task brief
    get no box (the citation checks refuse the last three by name)."""
    from types import SimpleNamespace

    from auto_research.guard.receipts import guard_commit
    from auto_research.harness.tools import ToolOutcome
    from auto_research.provenance.boxes import Box
    from auto_research.sources.receipts import mint_paper_receipt, mint_web_receipt

    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\nPD 4.0 +/- 0.2 per cent\n")
    paper = mint_paper_receipt(unit.store, pdf, source="lib", title="A polarimetry paper")
    web = mint_web_receipt(unit.store, "https://example.org", "PD is 4 per cent", source=UNIT)
    request = unit.store.mint_input("Measure PD in 2-8 keV.", kind="human", produced_by="research_request")
    brief = unit.store.mint_input("Fit 2-8 keV.")
    session = SimpleNamespace(last_commit_sha=None, branch="ai", submits_used=1, submit_cap=3,
                              tool_spec=SimpleNamespace(proposed_tool_name="t"))

    async def commit():
        session.last_commit_sha = "ab" * 20
        return ToolOutcome(text="committed")

    asyncio.run(guard_commit(unit.scope, session, commit))
    (commit_receipt,) = unit.store.receipts(kind="commit")
    unit.backend.returns["catalog"] = "navigation"
    unit.backend.answers["catalog"] = lambda sent: {"records": [{"key": "obs/0100"}]}
    from auto_research.guard.receipts import guard_toolkit_call

    listing_manifest = {"type": "object", "properties": {"src": MANIFEST["properties"]["src"]}}
    entry = unit.backend.tool_entry
    unit.backend.tool_entry = lambda name: entry(name) if name != "catalog" else type(entry(name))(
        producer=f"{TOOLKIT}.pkg.catalog", schema=listing_manifest, module="pkg.lib", fn="catalog",
        returns="navigation")
    out = asyncio.run(guard_toolkit_call(unit.backend, "catalog", {"src": RECORD}, unit.scope))
    assert not out.is_error, out.text
    (listing,) = [r for r in unit.store.receipts(source=UNIT, kind="result") if r.produced_by.endswith("catalog")]

    assert unit.box(f'{{{{{paper.handle} "4.0 +/- 0.2" Table 2}}}}').box is Box.PAPER
    assert unit.box(f"{{{{{commit_receipt.handle}#/submissions_used}}}}").box is Box.FIXED
    assert unit.box(f'{{{{{request.handle} "2-8 keV"}}}}').box is Box.CHOICE
    for text in (f"{{{{{paper.handle}}}}}", f"{{{{{listing.handle}#/records/0/key}}}}",
                 f'{{{{{web.handle} "4 per cent"}}}}', f'{{{{{brief.handle} "2-8 keV"}}}}'):
        assert unit.box(text).box is None, text
    assert unit.box(f"{{{{{listing.handle}#/records/0/key}}}}").why == "a listing a tool returned"
    assert unit.box(f'{{{{{web.handle} "4 per cent"}}}}').why == "a web page"
    # D2: what a listing call was given is a choice like any call's; an argument that does not read
    # (not given, or a receipt holding no call's arguments) has no box.
    assert unit.box(f"{{{{{listing.handle}#/$args/src}}}}").box is Box.CHOICE
    for text in (f"{{{{{listing.handle}#/$args/nope}}}}", f"{{{{{listing.handle}#/$args}}}}",
                 f"{{{{{web.handle}#/$args/url}}}}", f"{{{{{request.handle}#/$args/x}}}}"):
        assert unit.box(text).box is None, text
    assert "took no argument 'nope'" in unit.box(f"{{{{{listing.handle}#/$args/nope}}}}").why


# ── lineage: the walk to the store ────────────────────────────────────────────────────────────


def _plain(sent: dict) -> dict:
    return {"value": 7.0}


def test_the_walk_ends_at_a_store_read_or_a_store_write(unit):
    """A call that read a record reaches that object version; a call that only wrote reaches what it
    wrote; one that only removed a version (a delete marker) reaches nothing, as does a typed-only
    call (a choice, ruling 6). An evidence box carries the object its chain reaches."""
    from auto_research.provenance.boxes import Box, store_end

    made = {"store": "db", "bucket": "products", "key": "spec/0100/ab12/spec.pha", "version_id": "w1"}
    unit.backend.answers["read"] = _plain
    unit.backend.answers["write"] = lambda sent: {"value": 7.0, "writes": [made]}
    unit.backend.answers["remove"] = lambda sent: {"value": 7.0, "writes": [{**made, "delete": True}]}
    unit.backend.answers["typed"] = _plain
    read = unit.call("read", {"src": RECORD})
    wrote = unit.call("write", {})
    removed = unit.call("remove", {})
    typed = unit.call("typed", {"threshold": {"value": 2.0, "reason": "r"}})

    assert (store_end(unit.store, read.handle).key, store_end(unit.store, read.handle).version_id) == (
        RECORD["key"], "v3")
    assert store_end(unit.store, wrote.handle).key == made["key"]
    assert store_end(unit.store, removed.handle) is None
    assert store_end(unit.store, typed.handle) is None
    boxed = unit.box(f"{{{{{read.handle}#/value}}}}")
    assert boxed.box is Box.EVIDENCE and boxed.store_object.key == RECORD["key"]
    assert "its chain reaches db raw/obs/0100/evt.fits@v3" in boxed.why
    unreached = unit.box(f"{{{{{removed.handle}#/value}}}}")
    assert unreached.box is Box.EVIDENCE and unreached.store_object is None
    assert "reaches no store object" in unreached.why
    assert unit.box(f"{{{{{typed.handle}#/value}}}}").box is Box.CHOICE


def test_a_value_computed_only_from_choices_is_a_choice_and_any_file_keeps_it_evidence(unit):
    """User ruling 6 (2026-11-28): a value a tool computed only from inputs an agent chose (every
    argument of every call on its chain a typed parameter, a declared default, or a ``$ref`` to such a
    value; no store read, no file; the output folder the runtime placed is no input) is a choice,
    "computed by <tool> from chosen inputs", its quotes and its products' too, and so is a value
    computed from a chosen-only product passed on as a file (its lineage is its origin's, main's call
    on review F4), absolute or relative. A chain holding an untracked file (a path no receipt of the
    run holds, a path the unit's opener does not answer, a typed parameter naming one), a setting or a
    path typed as written beside a linked file, (it names what the tool reads, review F1/F2), a
    delete marker, a missing receipt or one whose
    arguments are not on record is unknown and stays evidence with no store object, which the lineage
    job refuses."""
    from auto_research.provenance.boxes import CHOSEN_CHAIN, Box, lineage
    from auto_research.provenance.calls import canonical_args

    unit.backend.returns["model"] = {"$stdout": "measured", "$products": "measured", "/value": "measured",
                                     "/curve": "measured", "/threshold": {"role": "echo", "of": "threshold"}}
    unit.backend.answers["model"] = lambda sent: {"stdout": "flux = 4.25", "value": 4.25, "curve": [1.5, 2.5],
                                                  "threshold": sent["threshold"],
                                                  "files": {"model.txt": "flux = 4.25\n"}}
    unit.backend.answers["derive"] = lambda sent: {"value": 11.0, "echo": sent.get("ratios")}
    unit.backend.answers["remove"] = lambda sent: {"value": 7.0, "writes": [{**RECORD, "delete": True}]}
    typed = unit.call("model", {"threshold": {"value": 2.0, "reason": "the brief's cut"}})
    defaults = unit.call("model", {})
    chained = unit.call("derive", {"ratios": {"$ref": f"{typed.handle}#/curve"},
                                   "scale": {"value": 3.0, "reason": "r"}})
    passed_on = unit.call("derive", {"threshold": {"$ref": f"{typed.handle}#/$args/threshold"}})
    (product,) = unit.products(typed)
    loose = unit.cwd / "loose.csv"
    loose.write_text("a,b\n1,2\n", encoding="utf-8")
    on_file = unit.call("derive", {"csv_path": str(loose)})
    on_product = unit.call("derive", {"csv_path": str(product.path)})
    on_product_rel = unit.call("derive", {"csv_path": str(product.path.relative_to(unit.cwd))})
    product_and_loose = unit.call("derive", {"csv_path": str(product.path), "label": {"value": str(loose),
                                                                                      "reason": "r"}})
    product_and_setting = unit.call("derive", {"csv_path": str(product.path), "mode": "obs-0100"})
    unseen = unit.call("derive", {"csv_path": "/nowhere/the/opener/answers.fits"})
    typed_path = unit.call("derive", {"label": {"value": str(loose), "reason": "the table to read"}})
    after_file = unit.call("derive", {"ratios": {"$ref": f"{on_file.handle}#/value"}})
    setting = unit.call("model", {"threshold": {"value": 2.0, "reason": "r"}, "mode": "obs-0100"})
    removed = unit.call("remove", {})
    unrecorded = unit.store.mint(source=UNIT, kind="result", produced_by=f"{TOOLKIT}.pkg.old",
                                 toolkit_commit=RECORDED_COMMIT, data="value = 3",
                                 returned_sha256=unit.store.put_blob('{"value": 3}')[1])
    old_only = unit.call("derive", {"ratios": {"$ref": f"{unrecorded.handle}#/value"}})
    unit.store.put_blob(canonical_args({}))
    orphan = unit.store.mint(source=UNIT, kind="result", produced_by=f"{TOOLKIT}.pkg.old", args={},
                             toolkit_commit=RECORDED_COMMIT, data="value = 3", parents=["ghost:r9"],
                             returned_sha256=unit.store.put_blob('{"value": 3}')[1])

    for text in (f"{{{{{typed.handle}#/value}}}}", f"{{{{{defaults.handle}#/value}}}}",
                 f"{{{{{chained.handle}#/value}}}}", f"{{{{{passed_on.handle}#/value}}}}",
                 f'{{{{{typed.handle} "flux = 4.25"}}}}', f'{{{{{product.handle} "flux = 4.25"}}}}',
                 f"{{{{{chained.handle}#/echo/1}}}}", f"{{{{{on_product.handle}#/value}}}}",
                 f"{{{{{on_product_rel.handle}#/value}}}}"):
        boxed = unit.box(text)
        assert (boxed.box, boxed.store_object) == (Box.CHOICE, None), (text, boxed)
    assert unit.box(f"{{{{{typed.handle}#/value}}}}").why == f"computed by model from chosen inputs ({CHOSEN_CHAIN})"
    assert unit.box(f"{{{{{chained.handle}#/echo/1}}}}").why.endswith(
        f"computed by model from chosen inputs ({CHOSEN_CHAIN})")
    assert lineage(unit.store, chained.handle).only_choices
    for receipt in (on_file, product_and_loose, product_and_setting, unseen, typed_path, after_file, setting, removed, old_only, orphan):
        boxed = unit.box(f"{{{{{receipt.handle}#/value}}}}")
        assert (boxed.box, boxed.store_object) == (Box.EVIDENCE, None), (receipt.handle, boxed)
        assert "reaches no store object" in boxed.why
        assert not lineage(unit.store, receipt.handle).only_choices
    assert [i.path.name for i in typed_path.inputs] == ["loose.csv"]
    assert [i.receipt for i in on_product_rel.inputs] == [product.handle]
    assert unseen.inputs == [] and not unseen.flags  # the opener answered "absent": no input recorded
    assert unit.box(f"{{{{{unrecorded.handle}#/value}}}}").box is Box.EVIDENCE


def test_the_walk_follows_a_ref_chain_and_a_product_passed_as_a_path(unit):
    """A result computed from another result passed by ``$ref`` reaches what that one read; a call
    reading a product file passed as a path (an input whose bytes a receipt of the run holds) reaches
    what the product's call read; a product of a call that only wrote reaches the write through its
    call's result."""
    from auto_research.provenance.boxes import store_end

    made = {"store": "db", "bucket": "products", "key": "spec/0100/ab12/spec.pha", "version_id": "w1"}
    unit.backend.answers["reduce"] = lambda sent: {"rows": [1.0, 2.0], "files": {"spec.csv": "a,b\n1,2\n"}}
    unit.backend.answers["derive"] = _plain
    unit.backend.answers["store_it"] = lambda sent: {"value": 7.0, "writes": [made],
                                                     "files": {"note.txt": "stored 7.0\n"}}
    reduced = unit.call("reduce", {"src": RECORD})
    (spec,) = unit.products(reduced)
    by_ref = unit.call("derive", {"ratios": {"$ref": f"{reduced.handle}#/rows"}})
    twice = unit.call("derive", {"ratios": {"$ref": f"{by_ref.handle}#/value"}})
    by_path = unit.call("derive", {"csv_path": str(spec.path)})
    stored = unit.call("store_it", {})
    (note,) = unit.products(stored)

    assert by_ref.parents == [reduced.handle] and [i.receipt for i in by_path.inputs] == [spec.handle]
    for handle in (by_ref.handle, twice.handle, by_path.handle, spec.handle):
        assert store_end(unit.store, handle).key == RECORD["key"], handle
    assert store_end(unit.store, note.handle).key == made["key"]


def test_a_parameter_passed_on_by_args_reference_carries_no_lineage(unit):
    """``{"$ref": "h#/$args/x"}`` passes a parameter on (review F2): the call that took it reaches no
    store object through h; a parameter that h itself took by ``$ref`` from a result still leads the
    walk to that result's store read (a parameter passed by reference from a returned value)."""
    from auto_research.provenance.boxes import store_end

    unit.backend.answers["read"] = lambda sent: {"value": 7.0, "rows": [1.0, 2.0]}
    unit.backend.answers["derive"] = _plain
    fit = unit.call("read", {"src": RECORD, "threshold": {"value": 2.0, "reason": "r"}})
    typed_on = unit.call("derive", {"threshold": {"$ref": f"{fit.handle}#/$args/threshold"}})
    data = unit.call("derive", {"threshold": {"$ref": f"{fit.handle}#/rows/0"}})
    data_on = unit.call("derive", {"threshold": {"$ref": f"{data.handle}#/$args/threshold"}})
    twice_on = unit.call("derive", {"threshold": {"$ref": f"{data_on.handle}#/$args/threshold"}})

    assert typed_on.parents == [fit.handle] and store_end(unit.store, typed_on.handle) is None
    for receipt in (data_on, twice_on):
        assert store_end(unit.store, receipt.handle).key == RECORD["key"], receipt.handle


def test_the_walk_reads_the_store_read_a_later_call_made_of_an_earlier_write(unit):
    """A call reading an object version an earlier call of the run wrote: its read is linked to that
    call's receipt, and the walk ends at the read itself (the first store object on the chain)."""
    from auto_research.provenance.boxes import store_end

    made = {"store": "db", "bucket": "products", "key": "spec/0100/ab12/spec.pha", "version_id": "w1"}
    unit.backend.answers["write"] = lambda sent: {"value": 7.0, "writes": [made]}
    unit.backend.answers["read"] = _plain
    wrote = unit.call("write", {})
    read = unit.call("read", {"src": made})

    assert read.inputs[0].receipt == wrote.handle and read.parents == [wrote.handle]
    assert (store_end(unit.store, read.handle).bucket, store_end(unit.store, read.handle).version_id) == (
        "products", "w1")


def test_the_walk_stops_on_a_cycle_and_skips_handles_the_run_does_not_hold(tmp_path):
    """Receipts naming each other as parents (a damaged record; minting never makes one, but the store
    replays what it holds) and a parent missing from the run end the walk with no store object."""
    from auto_research.provenance import ReceiptStore
    from auto_research.provenance.boxes import store_end

    store = ReceiptStore(tmp_path / "receipts")
    first = store.mint(source=UNIT, kind="result", produced_by=f"{TOOLKIT}.pkg.a", data="{}",
                       parents=[f"{UNIT}:r2", "ghost:r9"])
    second = store.mint(source=UNIT, kind="result", produced_by=f"{TOOLKIT}.pkg.b", data="{}",
                        parents=[first.handle])
    assert (first.parents, second.parents) == ([f"{UNIT}:r2", "ghost:r9"], [first.handle])
    assert store_end(store, second.handle) is None and store_end(store, first.handle) is None
    assert store_end(store, "ghost:r1") is None


# ── role_at, the pure function ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("pointer, role", [
    ("/fit/kT", "measured"),
    ("/fit/norm", "constant"),
    ("/fit/norm/err", "constant"),       # a pattern covers everything under it
    ("/rows/3/store", "constant"),
    ("/rows/3/n", "measured"),
    ("/rows/0/q", "echo:q"),             # equal depth: the literal beats the *
    ("/rows/1/q", "measured"),
    ("/other", None),
    ("", None),
    ("/a~1b", "constant"),               # ~1 is /
    ("$stdout", "measured"),
    ("$products", None),
])
def test_role_at_picks_the_deepest_pattern_and_a_literal_over_a_wildcard(pointer, role):
    """The order the D1 static check leaves to rank only equal roles, here with different ones so it
    shows: the deepest covering pattern, then the first differing segment, a literal over ``*``."""
    from auto_research.provenance.boxes import role_at

    returns = {"$stdout": "measured", "/fit": "measured", "/fit/norm": "constant", "/rows/*": "measured",
               "/rows/*/store": "constant", "/rows/0/q": "echo:q", "/rows/*/q": "measured",
               "/a~1b": "constant"}
    assert role_at(returns, pointer) == role
    assert role_at({"": "navigation"}, pointer) == "navigation"
    assert role_at({"/*/x": "constant", "/a/*": "measured"}, "/a/x") == "measured"  # first difference: a


# ── slow: the lineage walk on the CI pipeline's real throwaway store ─────────────────────────


MIRROR = {"name": "db", "kind": "remote", "endpoint": "http://127.0.0.1:9", "buckets": ["raw", "products"],
          "catalog_dsn": "host=nowhere dbname=db user=nobody",
          "admin_env": {"s3_access_key": "UNSET_A", "s3_secret_key": "UNSET_B", "catalog_password": "UNSET_C"}}


@pytest.mark.slow
def test_the_walk_on_a_real_stores_records(tmp_path):
    """On a real throwaway store, the bracket reads the store's own records: a call that GETs its
    pinned record (the access log) reaches that version; a call that PUTs an object (the version
    listing) reaches what it wrote; a later call reading that version is linked to the writer and ends
    at its read; a result derived by ``$ref`` reaches the first call's record; a typed-only call
    reaches nothing. The same receipts the stand-in gives in the quick tier."""
    import boto3
    from botocore.config import Config

    from auto_research.provenance.boxes import Box, store_end
    from auto_research.store import ci
    from auto_research.store.config import RemoteStore
    from tests.fixtures.reach import close_openers

    with ci.throwaway(RemoteStore(**MIRROR)) as made:
        env = made.env
        client = boto3.client("s3", endpoint_url=env["AWS_ENDPOINT_URL_S3"], region_name=env["AWS_REGION"],
                              aws_access_key_id=env["AWS_ACCESS_KEY_ID"],
                              aws_secret_access_key=env["AWS_SECRET_ACCESS_KEY"],
                              config=Config(s3={"addressing_style": "path"}))
        admin = made.store.admin_client("s3")
        seeded = admin.put_object(Bucket="raw", Key="obs/0100/evt.fits", Body=b"events\n")
        record = {"store": "db", "bucket": "raw", "key": "obs/0100/evt.fits", "version_id": seeded["VersionId"]}
        try:
            unit = _Unit(tmp_path, records=made.records)

            def get(sent: dict) -> dict:
                src = sent["src"]
                body = client.get_object(Bucket=src["bucket"], Key=src["key"], VersionId=src["version_id"])
                return {"value": float(len(body["Body"].read()))}

            def put(sent: dict) -> dict:
                client.put_object(Bucket="products", Key="spec/0100/ab12/spec.pha", Body=b"spectrum\n")
                return {"value": 9.0}

            unit.backend.answers.update(read=get, write=put, derive=lambda sent: {"value": 11.0}, typed=_plain)
            read = unit.call("read", {"src": record})
            wrote = unit.call("write", {})
            (written,) = wrote.writes
            again = unit.call("read", {"src": {"store": "db", "bucket": "products", "key": written.key,
                                               "version_id": written.version_id}})
            derived = unit.call("derive", {"ratios": {"$ref": f"{read.handle}#/value"}})
            typed = unit.call("typed", {"threshold": {"value": 2.0, "reason": "r"}})

            reached = store_end(unit.store, read.handle)
            assert (reached.bucket, reached.key, reached.version_id) == ("raw", record["key"], record["version_id"])
            assert reached.sha256 == hashlib.sha256(b"events\n").hexdigest()
            assert (store_end(unit.store, wrote.handle).key, store_end(unit.store, wrote.handle).version_id) == (
                written.key, written.version_id)
            assert again.inputs[0].receipt == wrote.handle
            assert store_end(unit.store, again.handle).version_id == written.version_id
            assert store_end(unit.store, derived.handle).version_id == record["version_id"]
            assert store_end(unit.store, typed.handle) is None
            boxed = unit.box(f"{{{{{derived.handle}#/value}}}}")
            assert boxed.box is Box.EVIDENCE and boxed.store_object.version_id == record["version_id"]
        finally:
            close_openers()

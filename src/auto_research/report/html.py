"""Render the reviewer's accepted report as one self-contained HTML page with provenance popovers.

Beside the ``.tex`` when ``report_formats`` lists ``html``. Every value and quote the prose cites is
drawn in its box (``provenance.boxes.box_of``: evidence, choice, fixed, paper; a number written
outside a citation is text) and opens (tap, or hover with a mouse) what its box means, then the
chain that produced it as steps, newest first, ending where the store held the data:

    value -> <toolkit> · <package>.<function> (commit, environment, arguments) -> its inputs
          -> the earlier call ... -> store object (key, version, short hash)

The page gives a reader what they need to reproduce a number themselves — the tool, the commit,
the environment, the exact arguments (rebuilt from the run ledger and proven by the receipt's
hash), the inputs with their hashes, the toolkit's root path in each step's folded detail — and a
"copy reproduce code" button per tool. The runtime re-runs nothing (user ruling 2026-10-16: replay
is the human's). Its look is the agent map's (``ui/theme``'s tokens under the same names).

Text from the model, a tool or a receipt reaches the page only through :func:`html.escape`, so no
written text can draw a box; the page loads nothing external and carries one script of its own.
:func:`check_page` parses the written file back and refuses anything else (``on*`` attributes,
external sources, a second script, an unresolved popover, copy code whose arguments do not parse,
a box other than one the renderer draws).
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from pathlib import Path

from auto_research.provenance import ReceiptLookup
from auto_research.provenance.bindings import (
    ATTRIBUTION_KINDS,
    bind_cite,
    _Resolved,
    display_value,
    referenced_value,
)
from auto_research.provenance.boxes import Box, Boxed, box_of
from auto_research.provenance.syntax import parse, print_text
from auto_research.provenance.calls import LedgerCall, calls_by_receipt, ledger_calls
from auto_research.provenance.store import NOT_EVIDENCE_NAMES
from auto_research.report.figures import stage_figure_receipts
from auto_research.report.render import (
    BOX_LETTER, BOX_MEANING, MAX_TABLE_ROWS, receipt_box, report_attributions,
)
from auto_research.schemas.artifacts import InputFile, Receipt
from auto_research.schemas.report import Retirement
from auto_research.schemas.review import ReviewerReport
from auto_research.toolkit_contract import is_toolkit_producer

HTML_NAME = "report.html"

_ID_RE = re.compile(r"[^A-Za-z0-9]")


def _slug(handle: str) -> str:
    """A unique, id-safe name for a handle (``a-b:r1`` and ``a_b:r1`` stay apart)."""
    return _ID_RE.sub("-", handle) + "-" + hashlib.sha1(handle.encode("utf-8")).hexdigest()[:8]


def _pid(handle: str) -> str:
    """The popover id of a receipt's chain."""
    return "chain-" + _slug(handle)


def _aid(handle: str) -> str:
    """The anchor of a receipt's row in the provenance table."""
    return "rcpt-" + _slug(handle)


@dataclass
class HtmlResult:
    """One render: where the page went, what the model can fix, and the renderer's own faults."""

    html_path: Path | None
    problems: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    chains: list[str] = field(default_factory=list)


# -- the chain behind one receipt --------------------------------------------------------------


@dataclass
class _Step:
    """One tool call in a chain: the receipts it minted, its inputs, and its ledger call."""

    call_id: str
    receipts: list[Receipt]
    call: LedgerCall | None

    @property
    def first(self) -> Receipt:
        return self.receipts[0]


class _Chains:
    """Builds and renders the chain behind each receipt, each popover once."""

    def __init__(self, lookup: ReceiptLookup, calls: Sequence[LedgerCall]) -> None:
        self.lookup = lookup
        self.calls = calls
        self.wanted: list[str] = []

    def want(self, handle: str) -> str:
        if handle not in self.wanted:
            self.wanted.append(handle)
        return _pid(handle)

    def _closure(self, handle: str) -> list[Receipt]:
        seen: dict[str, Receipt] = {}
        stack = [handle]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            receipt = self.lookup.get(current)
            if receipt is None:
                continue
            seen[current] = receipt
            stack.extend(receipt.parents)
        return list(seen.values())

    def steps(self, handle: str) -> list[_Step]:
        closure = self._closure(handle)
        matched = calls_by_receipt(self.calls, closure)
        groups: dict[str, list[Receipt]] = {}
        for receipt in sorted(closure, key=lambda r: r.created_at):
            groups.setdefault(receipt.call_id or receipt.handle, []).append(receipt)
        return [
            _Step(call_id=key, receipts=group, call=matched.get(group[0].handle))
            for key, group in groups.items()
        ]

    def popover(self, handle: str) -> str:
        """The receipt's full chain, a panel: every step with its arguments, hashes and copy code."""
        receipt = self.lookup.get(handle)
        if receipt is None:
            body = "<p>This receipt is not in the run's store.</p>"
        elif receipt.kind in ("paper", "web"):
            body = _reference_body(receipt)
        else:
            body = self.stepper(handle, full=True)
        return (
            f'<div popover id="{_pid(handle)}" class="pop full" role="dialog" aria-label="Where {escape(handle)} comes from">'
            f'<div class="pop-head"><div><div class="eyebrow">Where it comes from</div>'
            f'<div class="pop-title">{escape(handle)}</div></div>{_close(_pid(handle))}</div>'
            f'<div class="pop-body">{body}</div></div>'
        )

    def stepper(self, handle: str, *, full: bool, value: str = "", read: bool = True) -> str:
        """The chain behind ``handle`` as steps, newest first, ending at what the store held: ``value``
        (the cited value's own step, when given), then each call (its tool, commit, environment and
        arguments) followed by what it read (an earlier step's file or result, a raw file, a store
        object). ``full``: every argument, each toolkit step's copy code and its hashes; else one line
        of arguments and the copy code of the cited step only. ``read=False``: the cited call alone,
        for a value that did not come from what the chain read (a choice, a fixed value)."""
        steps = self.steps(handle)
        if not read:
            steps = [step for step in steps if any(r.handle == handle for r in step.receipts)]
        made_by = {r.handle: step for step in steps for r in step.receipts}
        items = [value] if value else []
        for step in reversed(steps):
            cited = any(r.handle == handle for r in step.receipts)
            items.append(_tool_step(step, handle, self.lookup, full=full, copy=full or cited))
            if read:
                items += _input_steps(step, made_by, full=full)
        return f'<ol class="steps{" full" if full else ""}">{"".join(items)}</ol>'


def _close(pid: str) -> str:
    return (f'<button type="button" class="close" popovertarget="{pid}" popovertargetaction="hide" '
            'aria-label="Close">×</button>')


def _input_steps(step: _Step, made_by: Mapping[str, _Step], *, full: bool) -> list[str]:
    """What one call read, as steps: results and files an earlier step made, then raw files, then store
    objects last (the chain ends where the store held the data)."""
    first = step.first
    from_files = {item.receipt for item in first.inputs if item.receipt}
    made, raw, stored = [], [], []
    for item in first.inputs:
        if item.receipt and item.receipt in made_by:
            name = Path(item.path).name if item.object is None else item.object.key.rsplit("/", 1)[-1]
            made.append(_made_step(name, item.receipt, made_by))
        elif item.object is not None:
            stored.append(_store_step(item, full=full))
        else:
            raw.append(_file_step(item, full=full))
    for parent in first.parents:  # a result taken by `$ref` (provenance.refs), not named as a file
        if parent not in from_files:
            made.append(_made_step(parent, parent, made_by, ref=True))
    return made + raw + stored


def _made_step(name: str, handle: str, made_by: Mapping[str, _Step], *, ref: bool = False) -> str:
    producer = made_by.get(handle)
    tool = f", from {escape(_tool_name(producer.first)[0])}" if producer is not None else ""
    how = "passed by $ref" if ref else "input"
    source = escape(handle) if handle != name else ""
    note = f' <span class="muted">{(source + tool).lstrip(", ")}</span>' if source or tool else ""
    return (f'<li class="step data{" ref" if ref else ""}"><span class="k">{how}</span>'
            f'<span class="dname">{escape(name)}</span>{note}</li>')


def _store_step(item: InputFile, *, full: bool) -> str:
    obj = item.object
    detail = (f'<details><summary>detail</summary><div>sha256 <code>{escape(item.sha256)}</code>, {obj.size} bytes'
              + (f"<br>made by {escape(item.receipt)}" if item.receipt else "") + "</div></details>") if full else ""
    return (f'<li class="step store"><span class="k">store object</span>'
            f'<span class="dname">{escape(obj.key.rsplit("/", 1)[-1])}</span>'
            f'<div class="meta">store {escape(obj.store)} · <code>{escape(obj.bucket)}/{escape(obj.key)}</code> · '
            f'version <code>{escape(obj.version_id)}</code> · sha256 <code>{escape(item.sha256[:12])}</code></div>'
            f"{detail}</li>")


def _file_step(item: InputFile, *, full: bool) -> str:
    what = "folder listing" if item.basis == "listing" else "file"
    detail = (f'<details><summary>detail</summary><div>{what} <code>{escape(str(item.path))}</code><br>'
              f'sha256 <code>{escape(item.sha256)}</code>'
              + (f"<br>made by {escape(item.receipt)}" if item.receipt else "") + "</div></details>") if full else ""
    return (f'<li class="step file"><span class="k">{what}</span><span class="dname">{escape(Path(item.path).name)}</span> '
            f'<span class="muted">sha256 <code>{escape(item.sha256[:12])}</code></span>{detail}</li>')


def _output_html(receipt: Receipt, final: bool) -> str:
    label = receipt.caption or (Path(receipt.path).name if receipt.kind in ("data", "figure") else f"{receipt.kind} text")
    flags = f' <span class="flag">{escape(", ".join(receipt.flags))}</span>' if receipt.flags else ""
    mark = ' <span class="here">← the number is here</span>' if final else ""
    return (f'<span class="out{" final" if final else ""}">{escape(receipt.handle)} '
            f'{escape(label)}{flags}{mark}</span>')


def _toolkit_label(receipt: Receipt) -> str:
    """The toolkit a tool belongs to, by name: the one its receipt recorded, else its producer's prefix."""
    return receipt.toolkit or receipt.produced_by.split(".", 1)[0]


def _tool_name(receipt: Receipt) -> tuple[str, bool]:
    """``(display name, is a toolkit tool)``: ``<toolkit> · <package>.<function>`` (main's D7, look only;
    the toolkit's root path is shown in a step's detail). A toolkit tool by the toolkit its receipt
    recorded, so a report rendered under another contract keeps the mark."""
    if receipt.toolkit is not None or is_toolkit_producer(receipt.produced_by):
        return f"{_toolkit_label(receipt)} · {receipt.produced_by.split('.', 1)[1]}", True
    what = NOT_EVIDENCE_NAMES.get(receipt.produced_by)
    return (f"{receipt.produced_by} ({what})" if what else receipt.produced_by), False


def _tool_root(receipt: Receipt) -> str:
    return str(receipt.toolkit_root) if receipt.toolkit_root else "<toolkit root>"


def _env_record(fingerprint: str | None) -> dict:
    """The environment's lock record (name, prefix, boot file), when this host's lock store has it."""
    if not fingerprint:
        return {}
    try:
        from auto_research.env import env_lock_dir

        record = json.loads((env_lock_dir() / f"{fingerprint}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, ImportError):
        return {}
    return record if isinstance(record, dict) else {}


def _env_label(receipt: Receipt) -> str:
    if not receipt.env:
        return "environment not recorded" if is_toolkit_producer(receipt.produced_by) else ""
    name = _env_record(receipt.env).get("environment") or "its environment"
    return name + (", untested" if receipt.env_untested else "")


def _tool_step(step: _Step, cited: str, lookup: ReceiptLookup | None, *, full: bool, copy: bool) -> str:
    """One call as a step: its tool, commit and environment; its arguments (one line, or every one with
    ``full``); its copy-reproduce button when ``copy`` and the ledger rebuilt the call; with ``full``
    its outputs and, folded, its hashes and the toolkit's root path."""
    receipt = step.first
    name, toolkit = _tool_name(receipt)
    meta = [f"commit <code>{escape(receipt.toolkit_commit[:12])}</code>"] if receipt.toolkit_commit else []
    env = _env_label(receipt)
    if env:
        meta.append(escape(env) if env.startswith("environment") else f"environment {escape(env)}")
    parts = [f'<li class="step tool{"" if toolkit else " grey"}"><span class="k">tool</span>'
             f'<div class="tname">{escape(name)}</div>']
    if meta:
        parts.append(f'<div class="meta">{" · ".join(meta)}</div>')
    if step.call is not None:
        placed = {*(step.call.context.get("output_args") or {}), *(step.call.context.get("figure_args") or ())}
        paths = {str(item.path) for item in receipt.inputs}
        parts.append(_arguments_html(step.call.sent_args, lookup) if full else _argument_line(
            {k: v for k, v in step.call.sent_args.items() if k not in placed}, lookup, paths))
        if toolkit and copy:
            code, args_json = reproduce_code(receipt, step.call, lookup)
            parts.append(f'<button type="button" class="copy" data-code="{escape(code)}" '
                         f'data-args="{escape(args_json)}">copy reproduce code</button>')
    elif receipt.args_sha256:
        parts.append('<div class="muted">arguments: not rebuilt from the ledger</div>')
    if not full:  # what the call made, so a branch's inputs can be matched to their step
        parts.append('<div class="outs">made ' + ", ".join(escape(r.handle) for r in step.receipts) + "</div>")
    if full:
        parts.append('<div class="outs">' + " ".join(_output_html(r, r.handle == cited) for r in step.receipts)
                     + "</div>")
        verify = [f"toolkit {escape(_toolkit_label(receipt))} at <code>{escape(_tool_root(receipt))}</code>"] \
            if toolkit else []
        if receipt.toolkit_commit:
            verify.append(f"toolkit commit <code>{escape(receipt.toolkit_commit)}</code>")
        if receipt.env:
            verify.append(f"environment fingerprint <code>{escape(receipt.env)}</code>")
        if receipt.args_sha256:
            verify.append(f"arguments sha256 <code>{escape(receipt.args_sha256)}</code>")
        verify += [f"{escape(r.handle)} sha256 <code>{escape(r.sha256)}</code>" for r in step.receipts]
        parts.append(f'<details class="verify"><summary>verify</summary><div>{"<br>".join(verify)}</div></details>')
    return "".join(parts) + "</li>"


#: Each argument on a step's one line is cut to this many characters (its whole value in the full chain).
_ARG_LINE = 48


def _argument_line(args: Mapping[str, object], lookup: ReceiptLookup | None, paths: Iterable[str] = ()) -> str:
    """A call's arguments on one line, as a reader scans them: a path by its file name, a value passed
    by ``$ref`` as the value it carried and where from, a chosen parameter as its value (the caller
    leaves out where the call wrote: its outputs are the step's). A string is cut to its file name only
    when it is a path the call read (``paths``, its inputs) or an absolute path."""
    from auto_research.provenance.refs import RefError, refs_in, resolve_refs, typed_parameter

    store = getattr(lookup, "store", lookup)
    shown = []
    for key, value in sorted(args.items()):
        typed = typed_parameter(value)
        if typed is not None:
            value = typed[0]
        refs = refs_in(value) if store is not None else []
        source = ""
        if refs:
            try:
                value = resolve_refs({key: value}, store, lambda _h: True)[0][key]
                source = f" ← {', '.join(r.split('#', 1)[0] for r in refs)}"
            except (RefError, OSError, ValueError):
                pass
        if isinstance(value, dict) and isinstance(value.get("key"), str) and "bucket" in value:
            value = value["key"].rsplit("/", 1)[-1]  # a store record, by its object's name
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        if isinstance(value, str) and (value in paths or value.startswith("/")) and "\n" not in value:
            text = value.rstrip("/").rsplit("/", 1)[-1] or value
        text = text if len(text) <= _ARG_LINE else text[:_ARG_LINE] + "…"
        shown.append(f"<code>{escape(str(key))}</code> = {escape(text)}{escape(source)}")
    return f'<div class="argline">{" · ".join(shown)}</div>' if shown else ""


#: An argument longer than this is shown cut, with the whole value one click further.
_ARG_SHOWN = 160


def _arguments_html(args: Mapping[str, object], lookup: ReceiptLookup | None) -> str:
    """The call's arguments as a reader wants them: one line each, a value passed by ``$ref``
    shown as the value it carried and the result it came from, a typed parameter as its value and
    the reason it was chosen."""
    from auto_research.provenance.refs import RefError, refs_in, resolve_refs

    from auto_research.provenance.refs import typed_parameter

    store = getattr(lookup, "store", lookup)
    rows = []
    for key, value in sorted(args.items()):
        source = ""
        typed = typed_parameter(value)
        if typed is not None:  # a parameter the caller chose: the value, then why
            value, source = typed[0], f' <span class="muted">chosen: {escape(typed[1])}</span>'
        refs = refs_in(value) if store is not None else []
        if refs:
            try:
                value = resolve_refs({key: value}, store, lambda _h: True)[0][key]
                source = f' <span class="muted">← {escape(", ".join(refs))}</span>'
            except (RefError, OSError, ValueError):
                pass  # a failed, changed or unreadable result: the reference is shown as written
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        shown = escape(text if len(text) <= _ARG_SHOWN else text[:_ARG_SHOWN] + "…")
        whole = (f'<details><summary>whole value</summary><pre class="args">{escape(text)}</pre></details>'
                 if len(text) > _ARG_SHOWN else "")
        rows.append(f"<div><code>{escape(str(key))}</code> = <code>{shown}</code>{source}{whole}</div>")
    return f'<div class="args">{"".join(rows)}</div>' if rows else ""


def _arguments_inlined(value: object, store: object) -> object:
    """``value`` with each reference into an earlier call's arguments (``#/$args/…``) written as
    the value it names: a parameter the run chose, which a notebook takes as typed."""
    from auto_research.provenance.refs import ARGS_POINTER, RefError, _ref_text, argument_value, split_ref

    text = _ref_text(value)
    if text is not None:
        handle, pointer = split_ref(text)
        if pointer == ARGS_POINTER or pointer.startswith(ARGS_POINTER + "/"):
            try:
                return argument_value(store, handle, pointer)
            except (RefError, OSError, ValueError):
                return value
        return value
    if isinstance(value, dict):
        return {k: _arguments_inlined(v, store) for k, v in value.items()}
    if isinstance(value, list):
        return [_arguments_inlined(v, store) for v in value]
    return value


def reproduce_code(
    receipt: Receipt, call: LedgerCall, lookup: ReceiptLookup | None = None
) -> tuple[str, str]:
    """The notebook lines that rerun one toolkit call by hand, and the arguments JSON in them.

    Arguments passed by ``$ref`` (``provenance.refs``) stay references in the JSON; the lines add a
    resolver that reads each named result from the run's receipt store, so the rerun receives the
    same values the call did. Each argument the runtime placed in the call's own folder (an output,
    a figure path: ``provenance.calls.resolve_call_args``) is pointed at a fresh folder instead,
    keeping its file name, so a rerun leaves the run's receipted products as they are.
    """
    from auto_research.provenance.refs import refs_in, split_ref, typed_parameter

    # A typed parameter reaches the tool as its value; its reason stays in the call's record.
    sent = {key: (typed[0] if (typed := typed_parameter(value)) is not None else value)
            for key, value in call.sent_args.items()}
    store = getattr(lookup, "store", lookup)
    if store is not None:
        sent = _arguments_inlined(sent, store)
    args_json = json.dumps(sent, sort_keys=True, default=str)
    stored: dict[str, tuple[str, str, str]] = {}  # handle -> (path, sha256, "json" | "file")
    for ref in refs_in(sent):
        handle = split_ref(ref)[0]
        named = lookup.get(handle) if lookup is not None else None
        if named is None:
            stored[handle] = ("<not in this run's store>", "", "json")
        elif named.kind == "data":  # a file a tool wrote: passed as its path
            stored[handle] = (str(named.path), named.sha256, "file")
        elif named.returned_sha256:  # the keys the tool returned, stored by the runtime
            blob = Path(named.path).parent.parent / named.returned_sha256[:2] / named.returned_sha256
            stored[handle] = (str(blob), named.returned_sha256, "json")
        else:
            stored[handle] = (str(named.path), named.sha256, "json")
    root = str(receipt.toolkit_root) if receipt.toolkit_root else "<toolkit root>"
    fn = str(call.context.get("fn") or receipt.produced_by.rsplit(".", 1)[-1])
    module = str(call.context.get("module") or "")
    if not (fn.isidentifier() and module and all(part.isidentifier() for part in module.split("."))):
        # Every toolkit call runs in a unit's REPL, which records its module and function.
        handle = re.sub(r"[\r\n]+", " ", str(receipt.handle))
        return f"# {handle}: the ledger names no module and function for this call, so it has no reproduce code", args_json
    package = module.split(".", 1)[0]
    record = _env_record(receipt.env)

    def one_line(text: object) -> str:
        return re.sub(r"[\r\n]+", " ", str(text))

    lines = [f"# Reproduce {one_line(receipt.handle)}: {one_line(receipt.produced_by)}"]
    if receipt.toolkit_commit:
        lines.append(f"# toolkit {one_line(root)} at commit {one_line(receipt.toolkit_commit)}")
    if receipt.env:
        lines.append(f"# environment {one_line(record.get('environment') or '?')} (env:{receipt.env}); "
                     f"rebuild with auto_research.env.replay_environment({receipt.env!r})")
    if record.get("boot_file"):
        lines.append("# its REPL boot file runs first (recorded in the environment's lock)")
    if call.context.get("workdir"):
        lines.append(f"# the call ran in {one_line(call.context['workdir'])}; relative paths resolve there")
    lines.append("# other arguments naming output files point into the run's folders: change them to a "
                 "scratch folder so the run's receipted files stay as they are")
    lines.append("# a fresh interpreter: a tool relying on an earlier call's session needs that call first")
    lines.append("import json, sys")
    if receipt.toolkit_commit and receipt.toolkit_root:
        # The toolkit as it was when this result was made: the checkout when it is at that commit,
        # else that commit extracted beside it (`git archive`, which leaves the checkout untouched).
        lines += [
            "import io, subprocess, tarfile, tempfile",
            f"_root, _commit = {root!r}, {receipt.toolkit_commit!r}",
            "_git = lambda *a: subprocess.run(['git', '-C', _root, *a], capture_output=True)",
            "_head = _git('rev-parse', 'HEAD').stdout.decode().strip()",
            "_dirty = _git('status', '--porcelain', '--untracked-files=no').stdout.strip()",
            "if _head != _commit or _dirty:  # another commit, or uncommitted edits: use the commit itself",
            "    _out = _git('archive', _commit)",
            "    if _out.returncode:",
            "        raise RuntimeError(f'toolkit commit {_commit} cannot be read from {_root}: ' + _out.stderr.decode())",
            "    _root = tempfile.mkdtemp(prefix='toolkit-' + _commit[:8] + '-')",
            "    _tar = tarfile.open(fileobj=io.BytesIO(_out.stdout))",
            "    try:",
            "        _tar.extractall(_root, filter='data')",
            "    except TypeError:  # a Python without extraction filters",
            "        _tar.extractall(_root)",
            "sys.path.insert(0, _root)",
            f"for _name in [m for m in sys.modules if m.split('.')[0] == {package!r}]:",
            "    del sys.modules[_name]  # an earlier block's toolkit version, imported in this interpreter",
        ]
    else:
        lines.append(f"sys.path.insert(0, {root!r})")
    lines.append(f"from {module} import {fn}")
    if stored:
        lines += [
            '# {"$ref": "<handle>#<pointer>"} arguments are earlier results\' values: _ref reads each',
            "# from the run's receipt store (the JSON a tool returned, or a file's path), checked against its hash",
            "import hashlib",
            f"_STORED = {stored!r}",
            "def _ref(value):",
            "    if isinstance(value, str) and value.lstrip().startswith('{') and '$ref' in value:",
            "        try:",
            "            value = json.loads(value)  # a reference the model wrote as a JSON string",
            "        except ValueError:",
            "            return value",
            "    if isinstance(value, dict) and list(value) == ['$ref']:",
            "        handle, _, pointer = value['$ref'].partition('#')",
            "        pointer = '' if pointer.strip() == '/' else pointer",
            "        if pointer.strip().startswith('/$args'):",
            "            raise RuntimeError(f'{handle}#{pointer}: the earlier call\\'s recorded arguments could not be read when this page was made')",
            "        path, sha, form = _STORED[handle.strip()]",
            "        with open(path, 'rb') as f:",
            "            raw = f.read()",
            "        assert hashlib.sha256(raw).hexdigest() == sha, f'{handle}: stored bytes changed'",
            "        if form == 'file':",
            "            return path  # a file a tool wrote, passed as its path",
            "        out = json.loads(raw.decode('utf-8').split('\\n--- console ---\\n')[0])",
            "        for token in pointer.strip().split('/')[1:]:",
            "            token = token.replace('~1', '/').replace('~0', '~')",
            "            out = out[int(token)] if isinstance(out, list) else out[token]",
            "        return out",
            "    if isinstance(value, dict):",
            "        return {k: _ref(v) for k, v in value.items()}",
            "    if isinstance(value, list):",
            "        return [_ref(v) for v in value]",
            "    return value",
            f"args = _ref(json.loads({args_json!r}))",
        ]
    else:
        lines.append(f"args = json.loads({args_json!r})")
    placed = {name: shape for name, shape in (call.context.get("output_args") or {}).items()}
    placed.update({name: "file" for name in call.context.get("figure_args") or ()})
    placed = {name: shape for name, shape in placed.items() if name in sent}
    if placed:
        lines += [
            "import os, tempfile",
            "_out = tempfile.mkdtemp(prefix='reproduce-')  # a fresh folder for what this call writes",
            f"for _name, _shape in {placed!r}.items():",
            "    args[_name] = _out if _shape == 'folder' else os.path.join(_out, os.path.basename(args[_name]))",
        ]
    lines.append(f"out = {fn}(**args)")
    return "\n".join(lines), args_json


def _reference_body(receipt: Receipt) -> str:
    ids = receipt.ids or {}
    links = []
    for key, base in (("arxiv", "https://arxiv.org/abs/"), ("doi", "https://doi.org/"),
                      ("bibcode", "https://ui.adsabs.harvard.edu/abs/")):
        if ids.get(key):
            links.append(f'<a href="{escape(base + ids[key])}" rel="noopener">{escape(key)}: {escape(ids[key])}</a>')
    if ids.get("url") and not links and re.match(r"^https?://", ids["url"], re.IGNORECASE):
        links.append(f'<a href="{escape(ids["url"])}" rel="noopener">{escape(ids["url"])}</a>')
    return (f'<p>{escape(receipt.title or receipt.handle)}</p><p>{" · ".join(links)}</p>'
            f'<p class="muted">{escape(receipt.kind)}, sha256 <code>{escape(receipt.sha256[:12])}</code>. '
            "A value attributed to a paper is checked by a human against the PDF.</p>")


# -- prose ----------------------------------------------------------------------------------------

#: Each box in one line, for the page's legend chips and popovers (main's D4, 2026-12-08; the page only:
#: the full meanings, ``render.BOX_MEANING``, stay in both views).
BOX_SHORT = {
    Box.EVIDENCE: "computed by a toolkit tool from stored data",
    Box.CHOICE: "chosen, not measured from data",
    Box.FIXED: "a tool's default or constant",
    Box.PAPER: "attributed to a paper: check the PDF",
}

#: The legend under the title: the four boxes as chips, each with its one line; the full meanings folded
#: under "What the boxes mean"; then what a number outside a box is.
_LEGEND = (
    '<section class="legend" aria-label="How to read the boxes"><ul>'
    + "".join(f'<li class="chip"><span class="tag box-{box.value}">{box.value.capitalize()}</span> '
              f'<span class="short">{escape(BOX_SHORT[box])}</span></li>' for box in Box)
    + '</ul><p class="typed">' + escape("A number in the prose outside a box is the writer's own text.") + "</p>"
    + '<details class="legend-more"><summary>What the boxes mean</summary><dl>'
    + "".join(f"<dt>{_tag}</dt><dd>{escape(BOX_MEANING[box])}.</dd>" for box, _tag in (
        (b, f'<span class="tag box-{b.value}">{b.value.capitalize()}</span>') for b in Box))
    + "</dl></details></section>"
)


def _more(chain: str, receipt: Receipt | None) -> str:
    """The button from a popover to the full chain behind its receipt (a paper's record for a paper)."""
    text = ("The paper and its links" if receipt is not None and receipt.kind in ("paper", "web")
            else "Full chain: every argument, hash and reproduce code")
    return (f'<button type="button" class="more" popovertarget="{chain}" popovertargetaction="show">'
            f"{text} →</button>")


def _box_tag(box: Box) -> str:
    return f'<span class="tag box-{box.value}">{box.value.capitalize()}</span>'


@dataclass
class _Prose:
    lookup: ReceiptLookup
    own_source: str
    chains: _Chains
    problems: list[str] = field(default_factory=list)
    cited: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)
    _values: object = None

    def note(self, handle: str) -> None:
        if handle not in self.cited:
            self.cited.append(handle)

    def segments(self, text: str, label: str) -> list[tuple[int, int, str]]:
        """The citations in one field, as ``(start, end, html)`` over the parsed text: a whole
        receipt as its handle, every value and quote in the box ``provenance.boxes.box_of`` decides
        from its receipt (a number written outside a citation stays text, never a box)."""
        segments: list[tuple[int, int, str]] = []
        bindings = [bind_cite(cite, self.own_source) for cite in parse(text).cites]
        for binding in bindings:
            self.note(binding.handle)
            pid = self.chains.want(binding.handle)
            if binding.pointer is None and binding.quote is None:
                segments.append((binding.start, binding.end, (
                    f'<button type="button" class="cite" popovertarget="{pid}" popovertargetaction="show">'
                    f"[{escape(binding.handle)}]</button>")))
                continue
            boxed = box_of(self.lookup, binding)
            if boxed.refusal:  # the citation checks refuse it first (a quote of a declared log)
                self.problems.append(f"{label}: {boxed.refusal}")
                continue
            value: object = None
            if binding.pointer is not None:
                try:
                    if self._values is None:
                        self._values = _Resolved(self.lookup)  # each result parsed once per page
                    value = referenced_value(self._values, binding)
                except Exception as exc:  # noqa: BLE001 — the turn_end check refuses these first
                    self.problems.append(f"{label}: {{{{{binding.handle}#{binding.pointer}}}}} cannot be read ({exc}).")
                    continue
                plain = display_value(value)
                shown = _number_html(plain, value)
            else:
                plain = binding.quote or ""
                shown = escape(plain)
            pop = self._value_pop(binding, boxed, value, shown, pid)
            if boxed.box is None:  # no box: the value shows as it reads, never coloured as one
                html = (f'<button type="button" class="num" popovertarget="{pop}" popovertargetaction="show">'
                        f"{shown}</button>")
            else:
                box = boxed.box.value
                html = (f'<button type="button" class="num box box-{box}" data-box="{box}" '
                        f'aria-label="{escape(box)}: {escape(plain)}" popovertarget="{pop}" '
                        f'popovertargetaction="show">{shown}</button>')
            receipt = self.lookup.get(binding.handle)
            if binding.quote is not None and binding.locator and receipt is not None and receipt.kind in ATTRIBUTION_KINDS:
                # Where in the paper (a locator on any other quote is not shown, as in the .tex).
                html += f' <span class="muted" data-loc="1">({escape(binding.locator)})</span>'
            segments.append((binding.start, binding.end, html))
        return sorted(segments)

    def _value_pop(self, binding, boxed: Boxed, value: object, shown: str, chain: str) -> str:
        """A value's or quote's popover, placed beside it: the value; its box in words and why
        (``provenance.boxes.box_of``: an evidence value's chain to the store object it reaches, a
        choice's chooser and reason, a fixed value's default and commit, a paper value's place); where it
        is read; then the chain behind it as steps back to the store object, the cited step's copy code
        on it, and a button to the full chain (main's D5 b)."""
        from auto_research.provenance.refs import ARGS_POINTER, argument_source

        pid = f"val-{len(self.held) + 1}"
        receipt = self.lookup.get(binding.handle)
        tool = _tool_name(receipt)[0] if receipt is not None else binding.handle
        cite = (f'<button type="button" class="cite" popovertarget="{chain}" popovertargetaction="show">'
                f"[{escape(binding.handle)}]</button>")
        if boxed.box is None:
            what = f'<p class="why">No box: {escape(boxed.why.rstrip("."))}.</p>'
        else:
            what = (f'<p class="why">{_box_tag(boxed.box)} {escape(BOX_MEANING[boxed.box])}: '
                    f"{escape(boxed.why.rstrip('.'))}.</p>")
        pointer = binding.pointer
        if pointer is None:
            full = ""
            if binding.locator and receipt is not None and receipt.kind in ATTRIBUTION_KINDS:
                where = f"<p class='where'>Attributed to {cite}, at <code>{escape(binding.locator)}</code>.</p>"
            else:
                where = f"<p class='where'>Quoted from {cite}, which shows how it was produced.</p>"
            step = f"quoted from what {escape(tool)} printed, {escape(binding.handle)}"
        else:
            full = repr(value) if isinstance(value, float) else json.dumps(value, ensure_ascii=False)
            # The whole value under the shown one, when rounding or a power of ten changed how it reads.
            full = f'<div class="pop-sub">Full value <code>{escape(full)}</code></div>' if full != display_value(value) else ""
            if pointer == ARGS_POINTER or pointer.startswith(ARGS_POINTER + "/"):
                # A value the call was given, not one it returned (user ruling 4, 2026-11-23): it
                # describes the call and grounds no result; who set it and why.
                name = pointer[len(ARGS_POINTER) + 1:]
                store = getattr(self.lookup, "store", self.lookup)
                where = (f"<p class='where'>Given to call {cite}: argument <code>{escape(name)}</code> of the {escape(tool)} "
                         f"call, {escape(argument_source(store, binding.handle, pointer))}. It describes the call; "
                         "no result rests on it.</p>")
                step = f"argument <code>{escape(name)}</code> given to {escape(binding.handle)}"
            else:
                where = (f"<p class='where'>Field <code>{escape(pointer)}</code> of what {escape(tool)} returned, "
                         f"result {cite}, which shows how it was produced.</p>")
                step = f"field <code>{escape(pointer)}</code> of {escape(binding.handle)}"
        steps = ""
        if receipt is not None and receipt.kind not in ATTRIBUTION_KINDS and receipt.kind != "web":
            # Only an evidence value came from what its chain read; a choice or a fixed value was given
            # to its call or set by it, so its steps stop at that call (the full chain one click away).
            steps = self.chains.stepper(binding.handle, full=False, read=boxed.box is Box.EVIDENCE, value=(
                f'<li class="step value"><span class="k">value</span><span class="dname">{shown}</span> '
                f'<span class="muted">{step}</span></li>'))
        plain = binding.quote if binding.quote is not None else display_value(value)
        label = escape(f"{boxed.box.value + ': ' if boxed.box else ''}{plain}")
        self.held.append(
            f'<div popover id="{pid}" class="pop anchored" role="dialog" aria-label="{label}"><div class="pop-head">'
            f'<div><div class="pop-value">{shown}</div>{full}</div>{_close(pid)}</div><div class="pop-body">{what}{where}'
            f"{steps}{_more(chain, receipt)}</div></div>"
        )
        return pid

    def receipt_cite(self, handle: str, chain: str) -> str:
        """The reference of a table or figure shown from its receipt, in the receipt's box (main's
        call D2: ``render.receipt_box``), opening what the box means and the steps behind it; with no
        box, a plain reference to the chain."""
        receipt = self.lookup.get(handle)
        boxed = receipt_box(self.lookup, receipt) if receipt is not None else None
        if boxed is None:
            return (f'<button type="button" class="cite" popovertarget="{chain}" popovertargetaction="show">'
                    f"[{escape(handle)}]</button>")
        pid = f"val-{len(self.held) + 1}"
        box = boxed.box.value
        self.held.append(
            f'<div popover id="{pid}" class="pop anchored" role="dialog" aria-label="{escape(box)}: {escape(handle)}">'
            f'<div class="pop-head"><div class="pop-value">[{escape(handle)}]</div>{_close(pid)}</div>'
            f'<div class="pop-body"><p class="why">{_box_tag(boxed.box)} {escape(BOX_MEANING[boxed.box])}: '
            f"{escape(boxed.why)}.</p><p>Shown from {escape(handle)}: "
            f'<button type="button" class="cite" popovertarget="{chain}" popovertargetaction="show">'
            f"how it was produced</button>.</p>{self.chains.stepper(handle, full=False, read=boxed.box is Box.EVIDENCE)}"
            f"{_more(chain, receipt)}"
            "</div></div>")
        return (f'<button type="button" class="cite box box-{box}" data-box="{box}" '
                f'aria-label="{escape(box)}: {escape(handle)}" popovertarget="{pid}" '
                f'popovertargetaction="show">[{escape(handle)}]</button>')

    def inline(self, text: str, label: str) -> str:
        """One field → HTML: citations become buttons (values and quotes in their boxes); everything
        else, numbers included, is escaped text.
        Newlines are kept, so blocks can be split afterwards."""
        return _render_range(text, self.segments(text, label), 0, len(text))

    def block(self, text: str, label: str) -> str:
        """Paragraphs (blank line) and bullet lines ('- ') → HTML."""
        rendered = self.inline(text, label).strip()
        out = []
        for paragraph in re.split(r"\n\s*\n", rendered):
            lines = [line.rstrip() for line in paragraph.splitlines() if line.strip()]
            bullets = [line for line in lines if line.lstrip().startswith("- ")]
            if lines and len(bullets) == len(lines):
                out.append("<ul>" + "".join(f"<li>{b.lstrip()[2:]}</li>" for b in bullets) + "</ul>")
            elif lines:
                # Line breaks are kept: a line start is where the grounding check exempts a list
                # enumerator ("2. The model …"), and the page check reads it the same way.
                out.append("<p>" + "<br>\n".join(line.strip() for line in lines) + "</p>")
        return "".join(out)

    def cells(self, cells: Sequence[str], label: str, tag: str, numeric: set[int] = frozenset()) -> str:
        """One table row, rendered from the row's joined text (the form the check scanned), each
        cell from its own span of it (a column of numbers right-aligned)."""
        joined = " | ".join(cells)
        segments = self.segments(joined, label)
        out, start = [], 0
        for k, cell in enumerate(cells):
            end = start + len(cell)
            crossing = [s for s in segments if s[0] < end < s[1]]
            if crossing:
                self.problems.append(f"{label}: a quote spans two cells. Quote within one cell.")
            out.append(_cell(tag, _render_range(joined, segments, start, end), k in numeric))
            start = end + 3
        return "".join(out)


def _number_html(shown: str, value: object) -> str:
    """A displayed value in HTML: a float's ``2.48e7`` typeset as 2.48×10<sup>7</sup>; any other
    value (a string such as ``source1``) as written."""
    mantissa, sep, power = shown.partition("e")
    if isinstance(value, float) and sep and re.fullmatch(r"-?[0-9]+", power):
        return f"{escape(mantissa)}×10<sup>{int(power)}</sup>"
    return escape(shown)


def _render_range(text: str, segments: Sequence[tuple[int, int, str]], start: int, end: int) -> str:
    """``text[start:end]`` as HTML (the page view's printer, from the parsed text only): each
    citation that begins inside the range as its segment's HTML (its source when it has none),
    every other character escaped."""
    html = {seg_start: rendered for seg_start, _, rendered in segments}
    return print_text(parse(text), lambda cite: html.get(cite.start), escape, start, end)


_NUMBER = re.compile(r"[-+−]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?%?")


def _numeric_columns(rows: Sequence[Sequence[str]]) -> set[int]:
    """The columns whose every filled cell reads as a number: set right-aligned, so their digits line up."""
    width = max((len(row) for row in rows), default=0)
    return {k for k in range(width)
            if any(k < len(row) and row[k].strip() for row in rows)
            and all(_NUMBER.fullmatch(row[k].strip()) for row in rows if k < len(row) and row[k].strip())}


def _cell(tag: str, html: str, numeric: bool) -> str:
    return f'<{tag} class="n">{html}</{tag}>' if numeric else f"<{tag}>{html}</{tag}>"


def _table_html(table, number: int, prose: _Prose) -> tuple[str, list[str]]:
    from auto_research.report.render import check_table

    label = f"table {number}"
    rows, note, problems = check_table(table, number, prose.lookup)
    if problems:
        return "", problems
    caption = prose.inline(table.caption, f"{label} caption") if table.caption.strip() else ""
    head_label = f'<span class="label">Table {number}.</span> '
    if table.receipt:
        prose.note(table.receipt)
        pid = prose.chains.want(table.receipt)
        header, *data = rows
        more = len(data) - MAX_TABLE_ROWS
        shown = data[:MAX_TABLE_ROWS]
        numeric = _numeric_columns(shown)
        body = "".join("<tr>" + "".join(_cell("td", escape(c), k in numeric) for k, c in enumerate(row)) + "</tr>"
                       for row in shown)
        notes = "".join(f'<p class="muted">{escape(text)}</p>' for text in (
            note, f"{more} further rows are in {table.receipt}." if more > 0 else None) if text)
        return (f'<figure class="table"><figcaption>{head_label}{caption} '
                f'{prose.receipt_cite(table.receipt, pid)}</figcaption><div class="scroll"><table><thead><tr>'
                + "".join(_cell("th", escape(h), k in numeric) for k, h in enumerate(header))
                + f"</tr></thead><tbody>{body}</tbody></table></div>{notes}</figure>"), []
    numeric = _numeric_columns(table.rows)
    head = prose.cells(table.columns, f"{label} columns", "th", numeric)
    body = "".join("<tr>" + prose.cells(row, f"{label} row {j}", "td", numeric) + "</tr>"
                   for j, row in enumerate(table.rows, 1))
    return (f'<figure class="table"><figcaption>{head_label}{caption}</figcaption>'
            f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'
            "</div></figure>"), []


# -- the page ---------------------------------------------------------------------------------------

_IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")


def _data_uri(path: Path, mime: str) -> str:
    import base64

    return f"data:{mime};base64," + base64.b64encode(Path(path).read_bytes()).decode("ascii")


def render_html(
    report: ReviewerReport,
    lookup: ReceiptLookup,
    report_dir: Path,
    *,
    run_id: str,
    ledger: Path | None,
    own_source: str = "rev",
    write: bool = True,
    retired: Sequence[Retirement] = (),
) -> HtmlResult:
    """Write ``report_dir/report.html`` from a verified report.

    Every value and quote the report cites is drawn in its box (``provenance.boxes.box_of``); a
    number written outside a citation is text. ``ledger`` is the run's ``monitor.jsonl``: the arguments each call ran with are rebuilt from it.
    Nothing is written while a model-fixable problem stands, nor with ``write=False`` (another
    format of the same attempt has one); a written page the check refuses is removed. ``retired``, the store
    products a unit of the run retired, is the card before the references (module retire).
    """
    ledger_error = None
    try:
        calls = ledger_calls(ledger) if ledger is not None and Path(ledger).is_file() else []
    except OSError as exc:
        calls = []
        ledger_error = f"the run ledger could not be read ({exc}); arguments are not shown"
    chains = _Chains(lookup, calls)
    prose = _Prose(lookup=lookup, own_source=own_source, chains=chains)
    staged, problems = stage_figure_receipts(report.figures, lookup, report_dir) if write else ([], [])

    parts: list[str] = []
    title = prose.inline(report.title, "title").strip() if report.title.strip() else "Research report"
    if report.abstract.strip():
        parts.append(f'<section class="abstract lead"><h2>Abstract</h2>{prose.block(report.abstract, "abstract")}</section>')
    if report.key_findings:
        # Main's D3: the findings as a card under the abstract (the .tex keeps its own order). The card is
        # the page's one generic titled list, which a runtime-drawn section reuses.
        items = "".join(f"<li>{prose.inline(f, f'key_finding {k}').strip()}</li>"
                        for k, f in enumerate(report.key_findings, 1))
        parts.append(f'<section class="card findings"><h2>Key findings</h2><ul>{items}</ul></section>')
    for i, section in enumerate(report.sections, 1):
        parts.append(f"<section><h2>{prose.inline(section.heading, f'section {i} heading').strip()}</h2>"
                     f"{prose.block(section.body, f'section {i}')}</section>")
    for number, (receipt, relpath) in enumerate(staged, 1):
        prose.note(receipt.handle)
        pid = chains.want(receipt.handle)
        alt = escape(receipt.caption or receipt.handle)
        # Embedded, so the one file sent to a phone carries its figures (the staged copy is the one
        # whose bytes were re-hashed against the receipt); on a white plate, as plots are drawn for one.
        shown = (f'<div class="plate"><img src="{_data_uri(report_dir / relpath, receipt.mime_type or "")}" alt="{alt}"></div>'
                 if (receipt.mime_type or "") in _IMAGE_TYPES
                 else f'<a href="{escape(relpath)}">open the figure ({escape(receipt.mime_type or "file")})</a>')
        parts.append(
            f'<figure class="fig">{shown}<figcaption><span class="label">Figure {number}.</span> '
            f"{escape(receipt.caption or '')} {prose.receipt_cite(receipt.handle, pid)}</figcaption></figure>"
        )
    for number, table in enumerate(report.tables, 1):
        html, found = _table_html(table, number, prose)
        problems.extend(found)
        parts.append(html)
    problems.extend(prose.problems)
    if problems or not write:
        return HtmlResult(html_path=None, problems=list(dict.fromkeys(problems)))

    if retired:
        from auto_research.store.retire import size_text

        items = "".join(f"<li>{escape(r.instance)} retired {escape(f'{r.bucket}/{r.kind}/{r.subject}')} "
                        f"(<code>{escape(r.recipe_hash[:12])}</code>, {escape(size_text(r.size))}): "
                        f"{escape(r.reason)}</li>" for r in retired)
        parts.append('<section class="card retired"><h2>Products retired in this run</h2><ul>'
                     f"{items}</ul><p class=\"muted\">Removed from the data store during this run to free space; "
                     "the tool that made each can make it again.</p></section>")
    references = [r for h in prose.cited if (r := lookup.get(h)) is not None and r.kind in ("paper", "web")]
    if references:
        items = "".join(
            f'<li><button type="button" class="cite" popovertarget="{chains.want(r.handle)}" '
            f'popovertargetaction="show">[{escape(r.handle)}]</button> {escape(r.title or r.handle)}</li>'
            for r in references
        )
        parts.append(f"<section><h2>References</h2><ol>{items}</ol></section>")
    attributions = report_attributions(report, lookup, own_source=own_source)
    if attributions:
        rows = "".join(f"<tr><td>{escape(a.handle)}</td><td>{escape(a.value)}</td><td>{escape(a.locator)}</td></tr>"
                       for a in attributions)
        parts.append("<section><h2>Values to verify against the PDFs</h2><p>Each value is attributed to a paper "
                     "and was not checked against its text.</p><div class=\"scroll\"><table><thead><tr><th>Paper</th>"
                     f"<th>Value</th><th>Where</th></tr></thead><tbody>{rows}</tbody></table></div></section>")
    parts.append(_provenance_table(prose.cited, lookup, chains))
    if ledger_error:
        parts.append(f'<p class="muted">{escape(ledger_error)}</p>')

    popovers = "".join(chains.popover(h) for h in chains.wanted) + "".join(prose.held)
    page = _PAGE.format(
        title_text=escape(report.title or "Research report"), title=title, run_id=escape(run_id),
        body="".join(parts), popovers=popovers, css=_CSS, js=_JS, legend=_LEGEND,
    )
    report_dir.mkdir(parents=True, exist_ok=True)
    path = report_dir / HTML_NAME
    path.write_text(page, encoding="utf-8")
    errors = check_page(path)
    if errors:
        path.unlink(missing_ok=True)  # never leave a page the check refused where a human looks
    return HtmlResult(html_path=None if errors else path, errors=errors, chains=list(chains.wanted))


def _provenance_table(handles: Iterable[str], lookup: ReceiptLookup, chains: _Chains) -> str:
    """Every artifact the report cites: its handle (opening its chain), kind, tool by name, short hash and
    flags; the toolkit's root path, commit, environment and full hash folded in the row (main's D8)."""
    rows = []
    for handle in handles:
        receipt = lookup.get(handle)
        if receipt is None:
            continue
        name, toolkit = _tool_name(receipt)
        detail = [f"toolkit {escape(_toolkit_label(receipt))} at <code>{escape(_tool_root(receipt))}</code>"] \
            if toolkit else []
        if receipt.toolkit_commit:
            detail.append(f"commit <code>{escape(receipt.toolkit_commit)}</code>")
        if receipt.env:
            detail.append(f"environment {escape(_env_label(receipt))} <code>{escape(receipt.env)}</code>")
        detail.append(f"sha256 <code>{escape(receipt.sha256)}</code>")
        rows.append(
            f'<tr id="{_aid(handle)}"><td><button type="button" class="cite" popovertarget="{chains.want(handle)}" '
            f'popovertargetaction="show">{escape(handle)}</button></td><td>{escape(receipt.kind)}</td>'
            f'<td class="produced"><span class="tname">{escape(name)}</span><details><summary>detail</summary>'
            f'<div>{"<br>".join(detail)}</div></details></td><td><code>{escape(receipt.sha256[:12])}</code></td>'
            f"<td>{escape(', '.join(receipt.flags) or '—')}</td></tr>"
        )
    if not rows:
        return ""
    return ('<section class="provenance"><h2>Provenance</h2><p class="muted">Every artifact this report cites, as the '
            'runtime recorded it.</p><div class="scroll"><table class="prov"><colgroup><col class="c-handle">'
            '<col class="c-kind"><col class="c-tool"><col class="c-sha"><col class="c-flags"></colgroup><thead><tr>'
            "<th>Handle</th><th>Kind</th><th>Tool</th><th>SHA-256</th><th>Flags</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div></section>")


# -- the page's own check ---------------------------------------------------------------------------


_FORBIDDEN_TAGS = frozenset({"iframe", "frame", "base", "form", "object", "embed", "link"})
_VOID = frozenset({"area", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})


class _PageScan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: list[str] = []
        self.targets: list[str] = []
        self.sources: list[str] = []
        self.links: list[str] = []
        self.scripts = 0
        self.handlers: list[str] = []
        self.forbidden: list[str] = []
        self.codes: list[tuple[str, str]] = []
        self.boxes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: v or "" for k, v in attrs}
        if values.get("id"):
            self.ids.append(values["id"])
        if values.get("popovertarget"):
            self.targets.append(values["popovertarget"])
        if tag == "script":
            self.scripts += 1
        if tag in _FORBIDDEN_TAGS or (tag == "meta" and "http-equiv" in values):
            self.forbidden.append(tag)
        for key in ("src", "srcset", "data", "poster", "action", "formaction", "background"):
            if values.get(key):
                self.sources.append(values[key])
        if tag == "a" and values.get("href"):
            self.links.append(values["href"])
        self.handlers.extend(name for name in values if name.lower().startswith("on") or name.lower() == "style")
        if "data-code" in values:
            self.codes.append((values["data-code"], values.get("data-args", "")))
        classes = values.get("class", "").split()
        if "box" in classes or "data-box" in values:
            # Only the renderer draws a box: a button naming one of the four boxes, its class and
            # its data-box agreeing.
            box = values.get("data-box", "")
            if tag != "button" or box not in {b.value for b in Box} or "box" not in classes \
                    or f"box-{box}" not in classes or any(c.startswith("box-") and c != f"box-{box}" for c in classes):
                self.boxes.append(f"<{tag} class={values.get('class', '')!r} data-box={box!r}>")


def check_page(path: Path) -> list[str]:
    """Parse the written page back; every problem is the renderer's (the model never writes HTML).

    Refused: a popover target that does not exist, a duplicate id, anything loaded from outside
    the report folder, a link with a scheme other than http(s), a forbidden tag, an inline handler
    or ``style`` attribute, other than exactly one script, a copy block whose arguments do not
    parse back to the recorded JSON, and a box other than a button naming one of the four boxes.
    """
    scan = _PageScan()
    try:
        scan.feed(Path(path).read_text(encoding="utf-8"))
        scan.close()
    except (OSError, ValueError) as exc:
        return [f"report.html could not be parsed back: {exc}"]
    errors = []
    missing = sorted(set(scan.targets) - set(scan.ids))
    if missing:
        errors.append(f"report.html: popovers without a target: {', '.join(missing[:8])}")
    duplicates = sorted({i for i in scan.ids if scan.ids.count(i) > 1})
    if duplicates:
        errors.append(f"report.html: duplicate ids: {', '.join(duplicates[:8])}")
    external = [s[:60] for s in scan.sources
                if re.match(r"^[a-z][a-z0-9+.-]*:|^//|^/", s.strip(), re.IGNORECASE)
                and not re.match(r"^data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]*$", s.strip())]
    if external:
        errors.append(f"report.html loads something not beside it: {', '.join(external[:4])}")
    schemes = [h for h in scan.links
               if not re.match(r"^https?://", h.strip(), re.IGNORECASE)
               and (re.match(r"^\s*[a-z][a-z0-9+.-]*:", h, re.IGNORECASE) or h.strip().startswith("/"))]
    if schemes:
        errors.append(f"report.html links outside the page other than http(s): {', '.join(schemes[:4])}")
    if scan.forbidden:
        errors.append(f"report.html carries forbidden tags: {', '.join(sorted(set(scan.forbidden)))}")
    if scan.scripts != 1:
        errors.append(f"report.html carries {scan.scripts} scripts; it must carry its own one")
    if scan.handlers:
        errors.append(f"report.html carries inline handlers or styles: {', '.join(sorted(set(scan.handlers)))}")
    for code, args_json in scan.codes:
        try:
            # A call that took results by `$ref` has its literal wrapped in `_ref(...)`
            # (provenance.refs), and only such a call: the two shapes are exact alternatives.
            from auto_research.provenance.refs import refs_in

            expected = json.loads(args_json)
            shape = (r"^args = _ref\(json\.loads\((.*)\)\)$" if refs_in(expected)
                     else r"^args = json\.loads\((.*)\)$")
            literal = re.search(shape, code, re.MULTILINE)
            if literal is None or json.loads(ast.literal_eval(literal.group(1))) != expected:
                raise ValueError("arguments differ")
        except (ValueError, SyntaxError) as exc:
            errors.append(f"report.html: a reproduce block's arguments do not parse ({exc})")
            break
    if scan.boxes:
        errors.append(f"report.html: a box the renderer never draws: {', '.join(scan.boxes[:4])}")
    return errors


#: The page's tokens: the agent map's (``ui/theme/theme.css``, under the same names: one look; a test holds
#: them equal), light and dark; the fonts are the theme's stacks, system fonts only (the report's CSP loads none).
_LIGHT = {
    "background": "oklch(0.993 0.001 286)", "foreground": "oklch(0.21 0.008 286)", "card": "oklch(1 0 0)",
    "popover": "oklch(1 0 0)", "muted": "oklch(0.962 0.003 286)", "muted-foreground": "oklch(0.53 0.014 286)",
    "border": "oklch(0.915 0.004 286)", "ring": "oklch(0.62 0.15 258)", "destructive": "oklch(0.56 0.21 27)",
    "box-evidence": "#0a7d33", "box-evidence-bg": "#e6f4ea", "box-choice": "#0b57d0", "box-choice-bg": "#e8f0fe",
    "box-fixed": "#6b6b70", "box-fixed-bg": "#f1f1f3", "box-paper": "#9a5400", "box-paper-bg": "#fef3e0",
    "shadow": "0 12px 32px -8px rgb(0 0 0 / 18%), 0 2px 6px rgb(0 0 0 / 6%)",
}
_DARK = {
    "background": "oklch(0.165 0.004 286)", "foreground": "oklch(0.94 0.003 286)", "card": "oklch(0.2 0.005 286)",
    "popover": "oklch(0.215 0.005 286)", "muted": "oklch(0.25 0.006 286)", "muted-foreground": "oklch(0.69 0.012 286)",
    "border": "oklch(1 0 0 / 9%)", "ring": "oklch(0.68 0.14 258)", "destructive": "oklch(0.66 0.19 25)",
    "box-evidence": "#5fd38a", "box-evidence-bg": "#12301d", "box-choice": "#8ab4f8", "box-choice-bg": "#1f2a3d",
    "box-fixed": "#a0a0a8", "box-fixed-bg": "#26262b", "box-paper": "#fbbc04", "box-paper-bg": "#3a2c10",
    "shadow": "0 16px 40px -8px rgb(0 0 0 / 60%), 0 0 0 1px rgb(255 255 255 / 4%)",
}
_FIXED = {
    "radius": "0.7rem",
    "font-sans": '"Inter Variable", "Inter", ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif',
    "font-mono": '"JetBrains Mono Variable", "JetBrains Mono", ui-monospace, "SF Mono", Menlo, Consolas, monospace',
}


def _token_css(tokens: Mapping[str, str]) -> str:
    return ";".join(f"--{name}:{value}" for name, value in tokens.items())


_CSS = (
    ":root{" + _token_css({**_LIGHT, **_FIXED}) + "}\n"
    '@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){' + _token_css(_DARK) + "}}\n"
    ':root[data-theme="dark"]{' + _token_css(_DARK) + "}\n"
) + """*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--background);color:var(--foreground);font:16.5px/1.7 var(--font-sans);font-feature-settings:"cv11","ss01";-webkit-font-smoothing:antialiased}
main{max-width:44rem;margin:0 auto;padding:3.5rem 22px 5rem}
p{margin:.75rem 0}ul,ol{padding-left:1.3rem}li{margin:.25rem 0}
a{color:var(--ring)}
code,pre{font:.86em/1.5 var(--font-mono)}
.muted{color:var(--muted-foreground);font-size:.9em}
.head .eyebrow,.eyebrow{font:600 .72rem/1.4 var(--font-sans);letter-spacing:.09em;text-transform:uppercase;color:var(--muted-foreground);margin:0}
h1{font-size:2.1rem;line-height:1.18;letter-spacing:-.022em;font-weight:680;margin:.4rem 0 .7rem;text-wrap:balance}
.head .meta{color:var(--muted-foreground);font-size:.88rem;margin:0}
h2{font-size:1.22rem;line-height:1.3;letter-spacing:-.012em;font-weight:640;margin:2.6rem 0 .5rem}
.lead h2,.card h2{font:600 .72rem/1.4 var(--font-sans);letter-spacing:.09em;text-transform:uppercase;color:var(--muted-foreground);margin:2.2rem 0 .4rem}
.lead p{font-size:1.12rem;line-height:1.7}
.card{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:1rem 1.3rem 1.1rem;margin:1.8rem 0;box-shadow:0 1px 2px rgb(0 0 0 / 5%)}
.card h2{margin:0 0 .5rem}
.card ul{margin:0;padding-left:1.15rem}.card li{margin:.35rem 0}.card li::marker{color:var(--muted-foreground)}
.legend{margin:1.6rem 0 0;padding:.85rem 1rem;border:1px solid var(--border);border-radius:var(--radius);font-size:.84rem;line-height:1.45}
.legend ul{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:.5rem 1rem;list-style:none;margin:0;padding:0}
.legend li{margin:0;display:flex;flex-direction:column;align-items:flex-start;gap:.2rem}
.legend .short{color:var(--muted-foreground)}
.legend .typed{margin:.6rem 0 0;color:var(--muted-foreground);font-size:.8rem}
.legend details{margin-top:.4rem}
.legend summary,details summary{cursor:pointer;color:var(--muted-foreground);font-size:.8rem}
.legend dl{display:grid;grid-template-columns:auto 1fr;gap:.35rem .7rem;margin:.5rem 0 0}.legend dd{margin:0}
.box-evidence{--b:var(--box-evidence);--bb:var(--box-evidence-bg);--bs:solid}
.box-choice{--b:var(--box-choice);--bb:var(--box-choice-bg);--bs:dashed}
.box-fixed{--b:var(--box-fixed);--bb:var(--box-fixed-bg);--bs:dotted}
.box-paper{--b:var(--box-paper);--bb:var(--box-paper-bg);--bs:double}
button.num,button.cite,button.more,button.close,button.copy{font:inherit;color:inherit;background:none;border:0;padding:0;margin:0;cursor:pointer}
button.num{font-variant-numeric:tabular-nums}
button.box,.tag{color:var(--b);background:var(--bb);border:1px var(--bs) var(--b);border-radius:6px;-webkit-box-decoration-break:clone;box-decoration-break:clone}
button.box{padding:.02em .32em .02em .22em;font-weight:560;line-height:1.4}
button.box-paper,.tag.box-paper{border-width:3px}
button.box:hover{background:color-mix(in oklab,var(--bb),var(--b) 10%)}
.tag{display:inline-block;padding:0 .4em 0 .25em;font:600 .74rem/1.55 var(--font-sans);white-space:nowrap}
button.box::before,.tag::before{display:inline-block;font:700 .64em/1 var(--font-mono);padding:.2em .32em;margin-right:.32em;border-radius:3px;background:var(--b);color:var(--bb);vertical-align:.16em}
""" + "".join(f'.box-{box.value}::before{{content:"{letter}"}}\n' for box, letter in BOX_LETTER.items()) + """button:focus-visible,summary:focus-visible{outline:2px solid var(--ring);outline-offset:2px;border-radius:6px}
button.cite{font:.8em/1.4 var(--font-mono);color:var(--muted-foreground);text-decoration:underline dotted;text-underline-offset:3px}
button.cite.box{text-decoration:none;color:var(--b);padding:.05em .35em .05em .2em}
figure{margin:2.2rem 0}
figure.fig .plate{background:#fff;border:1px solid var(--border);border-radius:var(--radius);padding:.9rem;display:flex;justify-content:center}
.plate img{display:block;max-width:100%;height:auto}
figcaption{font-size:.88rem;line-height:1.55;color:var(--muted-foreground);margin:.7rem 0 0}
figcaption .label{font-weight:650;color:var(--foreground)}
figure.table figcaption{margin:0 0 .6rem}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:.9rem;font-variant-numeric:tabular-nums}
th{font:600 .74rem/1.4 var(--font-sans);letter-spacing:.04em;text-transform:uppercase;color:var(--muted-foreground);text-align:left;padding:.5rem .6rem;border-bottom:1px solid var(--border)}
td{padding:.5rem .6rem;border-bottom:1px solid var(--border);vertical-align:top;text-align:left}
th.n,td.n{text-align:right}
tbody tr:last-child td{border-bottom:0}
table.prov{table-layout:fixed;font-size:.84rem}
table.prov .c-handle{width:25%}table.prov .c-kind{width:10%}table.prov .c-tool{width:40%}table.prov .c-sha{width:17%}table.prov .c-flags{width:8%}
table.prov td code{font-size:.78rem}table.prov td > code{white-space:nowrap}
table.prov td{overflow-wrap:anywhere}
table.prov .tname{display:block}
table.prov details{margin-top:.2rem}table.prov details div{font-size:.78rem;color:var(--muted-foreground);margin-top:.3rem}
.data,.tool,.produced{min-width:0;overflow-wrap:anywhere}
[popover].pop{position:fixed;width:min(32rem,calc(100vw - 16px));max-height:min(80vh,42rem);overflow:auto;margin:auto;padding:0;background:var(--popover);color:var(--foreground);border:1px solid var(--border);border-radius:calc(var(--radius) + 2px);box-shadow:var(--shadow);font-size:13.5px;line-height:1.5;overscroll-behavior:contain}
[popover].pop.full{width:min(46rem,calc(100vw - 16px));max-height:85vh}
[popover].pop::backdrop{background:transparent}
.js [popover].pop:popover-open:not(.placed){visibility:hidden}
.js [popover].pop.at{inset:auto;margin:0}
.js [popover].pop.sheet{inset:auto 0 0 0;margin:0;width:100%;max-width:none;max-height:78vh;border-radius:16px 16px 0 0;border-bottom:0}
.pop-head{position:sticky;top:0;z-index:1;display:flex;align-items:flex-start;justify-content:space-between;gap:1rem;padding:.85rem 1rem .7rem;background:var(--popover);border-bottom:1px solid var(--border)}
.pop-value{font:620 1.4rem/1.25 var(--font-sans);font-variant-numeric:tabular-nums;letter-spacing:-.01em;overflow-wrap:anywhere}
.pop-title{font:600 .95rem/1.4 var(--font-mono);overflow-wrap:anywhere}
button.close{flex:none;width:1.9rem;height:1.9rem;border-radius:8px;font-size:1.25rem;line-height:1;color:var(--muted-foreground)}
button.close:hover{background:var(--muted);color:var(--foreground)}
.pop-body{padding:.6rem 1rem 1rem;overflow-wrap:anywhere}
.pop-body p{margin:.45rem 0}
.pop .why .tag{margin-right:.25em}
.pop-sub{font-size:12.5px;color:var(--muted-foreground);margin-top:.15rem}
.pop-body p.where{font-size:12.5px;color:var(--muted-foreground)}
.steps{list-style:none;margin:.9rem 0 .2rem;padding:0}
.step{position:relative;margin:0;padding:0 0 .85rem 1.75rem}
.step::before{content:"";position:absolute;left:.28rem;top:.42rem;width:.62rem;height:.62rem;border-radius:50%;background:var(--popover);border:2px solid var(--muted-foreground);box-sizing:border-box}
.step::after{content:"";position:absolute;left:.56rem;top:1.15rem;bottom:.1rem;width:2px;margin-left:-1px;background:var(--border)}
.step:last-child{padding-bottom:0}.step:last-child::after{display:none}
.step.value::before{border-color:var(--foreground);background:var(--foreground)}
.step.tool::before{border-radius:3px;border-color:var(--ring);background:var(--ring)}
.step.tool.grey::before{border-color:var(--muted-foreground);background:var(--muted-foreground)}
.step.store::before{width:.78rem;height:.78rem;left:.2rem;top:.36rem;border-radius:3px;border-color:var(--box-evidence);background:var(--box-evidence-bg)}
.step .k{display:block;font:600 .66rem/1.5 var(--font-sans);letter-spacing:.08em;text-transform:uppercase;color:var(--muted-foreground)}
.step .dname{font-weight:600}
.tname{font:600 13px/1.45 var(--font-mono);overflow-wrap:anywhere}
.step.grey .tname{color:var(--muted-foreground)}
.meta{font-size:12.5px;color:var(--muted-foreground);margin-top:.1rem}
.argline{font:12px/1.55 var(--font-mono);color:var(--muted-foreground);margin-top:.2rem}
.argline code{font:inherit;color:var(--foreground)}
.args{font-size:12.5px;margin-top:.3rem;max-height:16rem;overflow:auto}
.args > div{padding:.1rem 0}
pre.args{white-space:pre-wrap}
.outs{font-size:12.5px;margin-top:.3rem;color:var(--muted-foreground)}
.out.final{color:var(--foreground);font-weight:600}.here{color:var(--box-evidence)}
.flag{color:var(--destructive)}
details.verify,.step details{font-size:12px;margin-top:.3rem}
details.verify div,.step details div{color:var(--muted-foreground);margin-top:.25rem}
button.copy{display:inline-flex;align-items:center;gap:.35rem;margin-top:.45rem;padding:.25rem .6rem;border:1px solid var(--border);border-radius:7px;background:var(--muted);font:500 12px/1.4 var(--font-sans)}
button.copy::before{content:"⧉";font-size:1.05em;color:var(--muted-foreground)}
button.copy:hover,button.more:hover{border-color:var(--muted-foreground)}
button.more{display:block;width:100%;margin-top:.9rem;padding:.5rem .75rem;border:1px solid var(--border);border-radius:9px;background:var(--muted);font:500 13px/1.4 var(--font-sans);text-align:left}
@media (max-width:760px){.legend ul{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:640px){main{padding:2rem 16px 4rem}h1{font-size:1.65rem}
table.prov,table.prov tbody,table.prov tr,table.prov td{display:block;width:auto}
table.prov colgroup,table.prov thead{display:none}
table.prov tr{padding:.6rem 0;border-bottom:1px solid var(--border)}table.prov td{border:0;padding:.1rem 0}}
@media print{:root,:root:not([data-theme="light"]),:root[data-theme="dark"]{""" + _token_css(_LIGHT) + """}
body{font-size:11pt;background:#fff}main{max-width:none;padding:0}
[popover],button.copy,button.more,button.close,details.legend-more{display:none}
button.box,.tag{-webkit-print-color-adjust:exact;print-color-adjust:exact}
figure,table,tr,.card{break-inside:avoid}h2{break-after:avoid}
table.prov details > summary{display:none}}
"""

#: The page's one script. Without it every popover still opens (the native popover, centred). With it a
#: value's popover sits beside its value, below or above as the room is, scrolling inside past the window;
#: under 640 px wide every popover is a sheet along the window's bottom; focus goes to the popover's close
#: button when the keyboard or a tap opened it, and back to the value at Esc; a mouse opens a value's
#: popover by hovering it; the copy buttons copy their code.
_JS = """
(function(){
  var root = document.documentElement, M = 8, GAP = 6, timer = null, invoker = null, hovered = false;
  root.classList.add('js');
  var fine = window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches;
  function target(b){ return document.getElementById(b.getAttribute('popovertarget')); }
  document.addEventListener('click', function(e){
    var b = e.target && e.target.closest ? e.target.closest('button[popovertarget]') : null;
    if (b) { invoker = b; hovered = false; var t = target(b); if (t) t._hover = false; }
  }, true);
  function place(p){
    var vw = root.clientWidth, vh = window.innerHeight, from = p._from;
    p.classList.remove('at', 'sheet');
    p.style.top = p.style.left = p.style.maxHeight = '';
    if (vw < 640) { p.classList.add('sheet'); return; }
    if (!p.classList.contains('anchored') || !from || !from.isConnected) return;
    var r = from.getBoundingClientRect();
    if (r.bottom < 0 || r.top > vh) { try { p.hidePopover(); } catch (e) {} return; }
    p.classList.add('at');
    var w = p.offsetWidth, h = p.scrollHeight + 2;
    var below = vh - r.bottom - GAP - M, above = r.top - GAP - M, top, room;
    if (h <= below) { top = r.bottom + GAP; room = below; }
    else if (h <= above) { top = r.top - GAP - h; room = above; }
    else if (below >= above) { top = r.bottom + GAP; room = below; }
    else { top = M; room = above; }
    var left = Math.min(Math.max(M, r.left + r.width / 2 - w / 2), vw - w - M);
    p.style.maxHeight = room + 'px'; p.style.top = top + 'px'; p.style.left = Math.max(M, left) + 'px';
  }
  document.querySelectorAll('[popover]').forEach(function(p){
    p.addEventListener('beforetoggle', function(e){
      if (e.newState === 'open') { p._from = invoker; p._hover = hovered; p.classList.remove('placed'); }
    });
    p.addEventListener('toggle', function(e){
      if (e.newState === 'open') {
        place(p); p.classList.add('placed');
        if (!p._hover) { var c = p.querySelector('.close'); if (c) c.focus({preventScroll: true}); }
      } else if (p._from && !p._hover && (document.activeElement === document.body || p.contains(document.activeElement))) {
        p._from.focus({preventScroll: true});
      }
    });
    if (fine) {
      p.addEventListener('mouseleave', function(){ if (p._hover) timer = setTimeout(function(){ try { p.hidePopover(); } catch (e) {} }, 350); });
      p.addEventListener('mouseenter', function(){ clearTimeout(timer); });
    }
  });
  function replace(){ document.querySelectorAll('[popover].placed').forEach(function(p){ if (p.matches(':popover-open')) place(p); }); }
  window.addEventListener('resize', replace);
  // A print shows each provenance row's folded detail (the toolkit's root path, commit, full hash).
  var opened = [];
  window.addEventListener('beforeprint', function(){ document.querySelectorAll('table.prov details:not([open])').forEach(function(d){ d.open = true; opened.push(d); }); });
  window.addEventListener('afterprint', function(){ opened.forEach(function(d){ d.open = false; }); opened = []; });
  window.addEventListener('scroll', replace, {passive: true});
  if (fine) {
    document.querySelectorAll('main button.num, main figcaption button.cite.box').forEach(function(b){
      b.addEventListener('mouseenter', function(){
        clearTimeout(timer); var p = target(b);
        if (!p || p.matches(':popover-open') || root.clientWidth < 640) return;
        var pinned = Array.prototype.some.call(document.querySelectorAll('[popover]'), function(q){ return q.matches(':popover-open') && !q._hover; });
        if (pinned) return;  // a popover opened by a click stays until it is closed
        invoker = b; hovered = true;
        try { p.showPopover(); } catch (e) {}
      });
      b.addEventListener('mouseleave', function(){
        var p = target(b);
        timer = setTimeout(function(){ if (p && p._hover && !p.matches(':hover')) { try { p.hidePopover(); } catch (e) {} } }, 350);
      });
    });
  }
  document.querySelectorAll('button.copy').forEach(function(btn){
    btn.addEventListener('click', function(){
      var text = btn.getAttribute('data-code'), label = btn.textContent;
      function done(){ btn.textContent = 'copied'; setTimeout(function(){ btn.textContent = label; }, 1200); }
      function fallback(){ var t = document.createElement('textarea'); t.value = text; document.body.appendChild(t); t.select(); try { document.execCommand('copy'); done(); } catch (e) {} t.remove(); }
      if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(text).then(done, fallback); } else { fallback(); }
    });
  });
})();
"""

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{title_text}</title><style>{css}</style></head>
<body><main><header class="head"><p class="eyebrow">Research report</p><h1>{title}</h1><p class="meta">auto_research run <code>{run_id}</code> · Tap a boxed value (or hover it) to see what its box means and the chain that produced it.</p></header>
{legend}{body}</main>{popovers}<script>{js}</script></body></html>
"""

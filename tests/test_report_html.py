"""report.html: a reported number opens the chain that produced it (no LLM).

A worker's real loop runs two toolkit calls (the first writes a file the second reads) through the
real provider, ledger and receipt store; the reviewer's real `turn_end` check then renders the
page. Only the model and the tool process are fakes.
"""

import asyncio
import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

import auto_research.agents.react as react
from auto_research.agents.react import SandboxToolProvider
from auto_research.agents.reviewer_tools import ReviewerRender, reviewer_turn_problems
from auto_research.agents.roles import AnalystAgent
from auto_research.models import ModelResponse, ToolCall
from auto_research.monitor.events import RunMonitor
from auto_research.provenance import ReceiptStore, ScopedLookup
from auto_research.report.html import HTML_NAME, _pid, check_page
from auto_research.schemas.review import ReviewerReport, ReviewerSection, ReviewerTable
from tests.doubles import FakeRegistry
from tests.doubles import FakeSandbox
from tests.fixtures.store_records import RECORD, RECORD_SCHEMA, store_read
from tests.doubles import StoreRecordsStandIn
from tests.fixtures.toolkit import RECORDED_COMMIT
from tests.fixtures.reach import close_openers, opener_for
from tests.fresh_interpreter import run_blocks

LOAD, FIT = "research_toolkit.tk.load", "research_toolkit.tk.fit"


class _Model:
    def __init__(self, calls):
        self._calls = list(calls)

    async def call(self, messages, **kwargs):
        return ModelResponse(tool_calls=[self._calls.pop(0)]) if self._calls else ModelResponse(content="done")


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Two chained toolkit calls by a worker (the first reads a stored object, the store's records stood
    in for, and writes a file the second reads): the store, the ledger, the toolkit checkout."""
    calibration = tmp_path / "inputs" / "calibration.txt"  # a file the first call reads by path
    calibration.parent.mkdir()
    calibration.write_text("gain 1\n")
    root = tmp_path / "toolkit"
    root.mkdir()
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    (root / "tk.py").write_text("# the toolkit as committed\n")
    subprocess.run([*git, "add", "tk.py"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)

    work = tmp_path / "w0"
    work.mkdir()
    def tool(module, fn, args):
        if "subject" in args:  # the loader: writes its declared product into its own folder
            Path(args["out_path"]).write_text("E,counts\n2,10\n")
            return {"exit_code": 0, "stdout": f"wrote {args['out_path']}",
                    "products": [{"path": args["out_path"], "caption": "spectrum"}]}
        return {"exit_code": 0, "stdout": "PD = 4.02 ± 0.21 %\nchi2/dof = 1.8"}

    store = ReceiptStore(tmp_path / "receipts")
    ledger = tmp_path / "monitor.jsonl"
    registry = FakeRegistry(known={LOAD, FIT}, mcp=set(),
                             schema={"properties": {"subject": {"kind": "setting"}, "calibration": {"kind": "path"},
                                                    "out_path": {"kind": "output", "shape": "file"},
                                                    "csv_path": {"kind": "path"},
                                                    "model": {"kind": "setting"}, "src": RECORD_SCHEMA}})
    registry._root = root
    sandbox = FakeSandbox(tool_fn=tool)
    tools = SandboxToolProvider(registry, sandbox, cwd=work, receipts=store,
                                receipt_source="analyst_worker_0", opener=opener_for(tmp_path),
                                store_records=StoreRecordsStandIn())
    worker = AnalystAgent(model=_Model([
        ToolCall(id="c1", name=LOAD, arguments={"subject": "s1", "calibration": str(calibration),
                                                "out_path": "spectrum.csv", "src": dict(RECORD)}),
        ToolCall(id="c2", name=FIT, arguments={"csv_path": {"$ref": "analyst_worker_0:d1"}, "model": "<b>tbabs</b>"}),
    ]), prompt="p", monitor=RunMonitor(chatter=10, jsonl_path=ledger))
    worker.agent_key = "analyst_worker_0"
    asyncio.run(worker._react(seed_messages=[], tools=tools, action="analyze", cap=10))

    class Received:
        received = [args for _, _, args in sandbox.tool_calls]

    yield store, ledger, root, Received
    close_openers()


def run_received(run):
    return run[3].received


def _report(**overrides) -> ReviewerReport:
    fields = dict(
        accepted=True, rationale="The fit converged {{analyst_worker_0:r2}}.",
        title="Cyg X-1 polarization",
        abstract='We find {{analyst_worker_0:r2 "PD = 4.02 ± 0.21 %"}}.',
        sections=[ReviewerSection(heading="Fit", body='The fit gives {{analyst_worker_0:r2 "chi2/dof = 1.8"}}.\n\n- PD is {{analyst_worker_0:r2 "PD = 4.02 ± 0.21 %"}}')],
        key_findings=['{{analyst_worker_0:r2 "PD = 4.02 ± 0.21 %"}}.'],
    )
    fields.update(overrides)
    return ReviewerReport(**fields)


def _render(tmp_path, store, ledger, report, formats=("html",), admitted=("analyst_worker_0:r2",)):
    lookup = ScopedLookup(store, own_source="rev", admitted=list(admitted))
    render = ReviewerRender(report_dir=tmp_path / "report", run_id="run1", formats=formats, ledger=ledger)
    problems = reviewer_turn_problems(report, lookup=lookup, render=render)
    return problems, render


class _Scan(HTMLParser):
    def __init__(self):
        super().__init__()
        self.buttons, self.ids, self.codes = [], set(), []
        self._button = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if tag == "button" and (a.get("class") or "").startswith("num"):
            self._button = [a["popovertarget"], ""]
        if a.get("data-code"):
            self.codes.append(a["data-code"])

    def handle_data(self, data):
        if self._button is not None:
            self._button[1] += data

    def handle_endtag(self, tag):
        if tag == "button" and self._button is not None:
            self.buttons.append(tuple(self._button))
            self._button = None


def test_every_number_opens_the_chain_that_produced_it(tmp_path, run):
    store, ledger, root, _ = run
    problems, render = _render(tmp_path, store, ledger, _report())
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    scan = _Scan()
    scan.feed(page)
    numbers = {text for _, text in scan.buttons}
    assert {"PD = 4.02 ± 0.21 %", "chi2/dof = 1.8"} <= numbers
    r2 = _pid("analyst_worker_0:r2")
    # Each quote opens its own popover (its box, then a button to the chain behind its receipt).
    assert {target for target, _ in scan.buttons} <= scan.ids
    assert all(f'popovertarget="{r2}"' in _pop(page, target) for target, _ in scan.buttons)
    chain = _pop(page, r2)
    # Two steps, newest first (report_polish P3): the fit, then the load reading the stored object and a file.
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    assert chain.index("· tk.fit</div>") < chain.index("· tk.load</div>")
    assert "calibration.txt" in chain and re.search(r'<li class="step data">.*?analyst_worker_0:d1', chain, re.S)
    assert f"toolkit commit <code>{head.strip()}</code>" in chain
    assert "← the number is here" in chain


def test_a_numbered_list_keeps_its_page(tmp_path, run):
    store, ledger, _, _ = run
    problems, render = _render(tmp_path, store, ledger, _report(sections=[ReviewerSection(
        heading="Steps", body="Steps:\n1. The fit converged {{analyst_worker_0:r2}}.\n2. The model is adequate.")]))
    assert problems == [] and render.html_errors == [] and render.html.html_path.is_file()


def test_text_after_a_result_quote_is_refused_before_anything_renders(tmp_path, run):
    store, ledger, _, _ = run
    problems, _ = _render(tmp_path, store, ledger, _report(
        abstract='We find {{analyst_worker_0:r2 "4.02" so the PA is 99.9 deg}}.'))
    assert any("has text after its quote" in p for p in problems)


def test_a_value_reference_shows_its_display_value_and_the_full_value_one_click_away(tmp_path, run):
    store, ledger, _, _ = run
    result = store.mint(source="analyst_worker_0", kind="result", produced_by=FIT, toolkit_commit=RECORDED_COMMIT,
                        data=json.dumps({"pd_pct": 4.021534, "b_g": 24826061.57515391}), inputs=[store_read()])
    problems, render = _render(tmp_path, store, ledger, _report(
        abstract=f"We find PD = {{{{{result.handle}#/pd_pct}}}} % and B = {{{{{result.handle}#/b_g}}}} G."),
        admitted=("analyst_worker_0:r2", result.handle))
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    assert ">4.02</button>" in page and "2.48×10<sup>7</sup></button>" in page
    assert "<code>4.021534</code>" in page and "<code>/pd_pct</code>" in page
    assert "pd_pct" not in page.split("<main", 1)[-1].split("popover", 1)[0]  # no key name in prose


def test_copy_reproduce_code_carries_the_exact_arguments(tmp_path, run):
    store, ledger, root, _ = run
    _, render = _render(tmp_path, store, ledger, _report())
    scan = _Scan()
    scan.feed(render.html.html_path.read_text())
    fit = next(c for c in scan.codes if "research_toolkit.tk.fit" in c)
    assert "from mod import fn" in fit and f"_root, _commit = {str(root.resolve())!r}" in fit
    assert "sys.path.insert(0, _root)" in fit
    args = json.loads(eval(re.search(r"^args = _ref\(json\.loads\((.*)\)\)$", fit, re.M).group(1)))  # noqa: S307 — our literal
    fit_receipt = store.get("analyst_worker_0:r2")
    product = store.get("analyst_worker_0:d1")
    # The file the loader declared passes by reference; `_ref` reads it back as its path, checked.
    assert args["csv_path"] == {"$ref": "analyst_worker_0:d1"} and "calibration" not in args
    assert f"'analyst_worker_0:d1': ({str(product.path)!r}, {product.sha256!r}, 'file')" in fit
    assert args["model"] == "<b>tbabs</b>" and fit_receipt.args_sha256  # rebuilt, and proven by the hash
    received = run_received(run)[-1]  # exactly what the tool process received
    assert received.pop("csv_path") == str(product.path) and {**args, "csv_path": None} == {**received, "csv_path": None}


def test_model_text_and_tool_arguments_stay_inert(tmp_path, run):
    store, ledger, _, _ = run
    # Numberless, so the grounding check accepts it and the page is rendered.
    attack = '<script>alert("x")</script><img src=x onerror=alert("y")> </div><div popover id="chain-x">'
    problems, render = _render(tmp_path, store, ledger, _report(
        title=f"Report {attack}", sections=[ReviewerSection(heading=attack, body=f"{attack} PD is {{{{analyst_worker_0:r2 \"PD = 4.02 ± 0.21 %\"}}}}.")],
    ))
    assert problems == []
    page = render.html.html_path.read_text()
    assert "<script>alert" not in page and "<img src=x" not in page and "<b>tbabs</b>" not in page
    assert check_page(render.html.html_path) == []


def test_the_page_check_refuses_what_the_renderer_never_writes(tmp_path, run):
    store, ledger, _, _ = run
    _, render = _render(tmp_path, store, ledger, _report())
    path = render.html.html_path
    good = path.read_text()
    for tamper in ('<img src="https://evil/x.png">', '<p onclick="x()">', "<script>1</script>",
                   '<button popovertarget="chain-nowhere">', '<link rel="stylesheet" href="//cdn/x.css">'):
        path.write_text(good.replace("</main>", tamper + "</main>"))
        assert check_page(path), tamper
    path.write_text(good.replace("args = json.loads(", "args = json.loads(&#x27;{&#x27; + "))
    assert any("reproduce" in e for e in check_page(path))


def test_each_format_runs_only_when_listed(tmp_path, run):
    store, ledger, _, _ = run
    _, html_only = _render(tmp_path, store, ledger, _report(), formats=("html",))
    assert html_only.render is None and html_only.html.html_path.name == HTML_NAME
    _, none = _render(tmp_path, store, ledger, _report(), formats=("jsonl",))
    assert none.attempts == 0 and none.html is None
    (tmp_path / "report" / HTML_NAME).unlink()
    _, tex_only = _render(tmp_path, store, ledger, _report(), formats=("tex",))
    assert tex_only.html is None and not (tmp_path / "report" / HTML_NAME).exists()


def test_a_missing_ledger_shows_the_chain_without_arguments(tmp_path, run):
    store, _, _, _ = run
    problems, render = _render(tmp_path, store, tmp_path / "absent.jsonl", _report())
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    assert "not rebuilt from the ledger" in page and "copy reproduce code" not in page


def _page_numbers(render):
    scan = _Scan()
    scan.feed(render.html.html_path.read_text())
    return [text for _, text in scan.buttons]


def test_whitespace_around_a_field_never_unlinks_its_numbers(tmp_path, run):
    store, ledger, _, _ = run
    problems, render = _render(tmp_path, store, ledger, _report(
        abstract='\nWe find {{analyst_worker_0:r2 "PD = 4.02 ± 0.21 %"}}.\n',
        sections=[ReviewerSection(heading=" Fit ", body='\n\nThe fit gives {{analyst_worker_0:r2 "chi2/dof = 1.8"}}.\n')],
    ))
    assert problems == [] and render.html_errors == []
    assert {"PD = 4.02 ± 0.21 %", "chi2/dof = 1.8"} <= set(_page_numbers(render))


@pytest.mark.parametrize("table, expect", [
    (ReviewerTable(caption="T", receipt="analyst_worker_0:r9"), "not a receipt you can cite"),
    (ReviewerTable(caption="T", receipt="analyst_worker_0:r2", columns=["a"], rows=[["b"]]), "Fill one form"),
    (ReviewerTable(caption="T"), "neither a receipt nor columns"),
    (ReviewerTable(caption="T", columns=["a", "b"], rows=[["only one"]]), "different number of cells"),
])
def test_an_html_only_report_checks_its_tables_like_tex(tmp_path, run, table, expect):
    store, ledger, _, _ = run
    problems, render = _render(tmp_path, store, ledger, _report(tables=[table]))
    assert any(expect in p for p in problems) and not (tmp_path / "report" / HTML_NAME).exists()


def test_a_cell_holding_the_separator_keeps_its_rows_numbers_linked(tmp_path, run):
    store, ledger, _, _ = run
    table = ReviewerTable(caption="Fit", columns=["quantity | unit", "value"],
                          rows=[["PD | %", '{{analyst_worker_0:r2 "PD = 4.02 ± 0.21 %"}}']])
    problems, render = _render(tmp_path, store, ledger, _report(tables=[table]))
    assert problems == [] and render.html_errors == []
    assert "PD = 4.02 ± 0.21 %" in _page_numbers(render)


def test_a_typed_number_is_text_on_the_page_never_a_box(tmp_path, run):
    """User ruling 2026-11-28 (value boxes): a number typed outside a citation is text; the turn is
    accepted and the page prints it as written, in no box."""
    store, ledger, _, _ = run
    title = "PD of 4.02 in Swift J1727.8–1613 over 2–8 keV"
    problems, render = _render(tmp_path, store, ledger, _report(title=title))
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    assert title in page and "4.02</button>" not in page


def test_a_renderer_fault_in_one_format_never_stops_the_other(tmp_path, run, monkeypatch):
    import auto_research.agents.reviewer_tools as reviewer_tools

    store, ledger, _, _ = run
    monkeypatch.setattr(reviewer_tools, "render_report", lambda *a, **k: 1 / 0)
    problems, render = _render(tmp_path, store, ledger, _report(), formats=("tex", "html"))
    assert problems == [] and "ZeroDivisionError" in render.renderer_errors[0]
    assert render.html.html_path.is_file()


def test_a_page_the_check_refuses_is_removed(tmp_path, run, monkeypatch):
    import auto_research.report.html as html

    store, ledger, _, _ = run
    monkeypatch.setattr(html, "check_page", lambda path: ["refused"])
    _, render = _render(tmp_path, store, ledger, _report())
    assert render.html.html_path is None and render.html_errors == ["refused"]
    assert not (tmp_path / "report" / HTML_NAME).exists()


def test_the_page_check_refuses_schemes_duplicates_and_styles(tmp_path, run):
    store, ledger, _, _ = run
    _, render = _render(tmp_path, store, ledger, _report())
    path = render.html.html_path
    good = path.read_text()
    for tamper in ('<a href="javascript:alert(1)">x</a>', '<iframe src="x.html"></iframe>',
                   '<p id="held-1"></p><p id="held-1"></p>', '<p style="background:url(x)">'):
        path.write_text(good.replace("</main>", tamper + "</main>"))
        assert check_page(path), tamper


def test_a_quote_holding_braces_in_a_table_cell_is_accepted(tmp_path, run):
    from auto_research.report.render import check_table

    store, _, _, _ = run
    table = ReviewerTable(caption="T", columns=["fit", "value"],
                          rows=[["{{analyst_worker_0:r2 \"PD = 4.02\"}}", "x {'k': {'v': 1}}"]])
    assert check_table(table, 1, store)[2] == []
    split = ReviewerTable(caption="T", columns=["a", "b"], rows=[['{{analyst_worker_0:r2 "PD', '4.02"}}']])
    assert "split across cells" in check_table(split, 1, store)[2][0]


@pytest.mark.parametrize("formats", [("html",), ("tex",)])
def test_a_table_receipt_must_be_evidence(tmp_path, run, formats):
    """A CSV a read or the shell produced is not "a table a tool computed" (user ruling 2026-10-17)."""
    store, ledger, _, _ = run
    read = store.mint(source="analyst_worker_0", kind="result", produced_by="read_file", data="a,b\n1,2\n")
    problems, _ = _render(tmp_path, store, ledger, _report(tables=[ReviewerTable(caption="T", receipt=read.handle)]),
                          formats=formats, admitted=("analyst_worker_0:r2", read.handle))
    assert any("a file you read" in p and "toolkit result" in p for p in problems), problems


def test_figures_are_embedded_so_the_page_travels_alone(tmp_path, run):
    import struct
    import zlib

    store, ledger, _, _ = run

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = tmp_path / "w0" / "plot.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                    + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")) + chunk(b"IEND", b""))
    figure = store.mint(source="analyst_worker_0", kind="figure", produced_by="research_toolkit.tk.plot", toolkit_commit=RECORDED_COMMIT,
                        path=png, caption="PD vs E", mime_type="image/png", inputs=[store_read()])
    problems, render = _render(tmp_path, store, ledger, _report(figures=[figure.handle]),
                               admitted=("analyst_worker_0:r2", figure.handle))
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    assert 'src="data:image/png;base64,' in page and 'src="figures/' not in page


def test_html_is_a_report_format_the_run_and_the_cli_accept():
    from auto_research.cli.main import build_parser
    from auto_research.graph.runtime import _normalize_report_formats

    assert _normalize_report_formats(["html", "jsonl"], ["tex"]) == ["html", "jsonl"]
    assert _normalize_report_formats(None, ["html"]) == ["html"]
    with pytest.raises(ValueError):
        _normalize_report_formats(None, ["htm"])  # a typo in the config is refused too
    args = build_parser().parse_args(["--report-format", "html", "question?"])
    assert args.report_formats == ["html"]


def test_reproduce_code_runs_the_toolkit_at_the_results_commit_when_the_checkout_moved_on(tmp_path, run):
    """Run faraday-refs-20261026: 218 of 249 blocks ran the live checkout, not their commit."""
    store, ledger, root, _ = run
    _, render = _render(tmp_path, store, ledger, _report())
    scan = _Scan()
    scan.feed(render.html.html_path.read_text())
    fit = next(c for c in scan.codes if "research_toolkit.tk.fit" in c)
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
    (root / "added_later.py").write_text("x = 1\n")
    subprocess.run([*git, "add", "added_later.py"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "later"], check=True)
    pin = fit[: fit.index("sys.path.insert(0, _root)")]
    scope: dict = {}
    exec(pin, scope)  # noqa: S102 — our own generated lines
    assert scope["_root"] != str(root.resolve()) and not (Path(scope["_root"]) / "added_later.py").exists()


def test_a_call_whose_ledger_names_no_module_gets_no_reproduce_code(tmp_path):
    """Every toolkit call runs in a unit's REPL, which records its module and function; a call
    without them (a hand-edited ledger) is said to have no reproduce code, never guessed."""
    from auto_research.provenance.calls import LedgerCall
    from auto_research.report.html import reproduce_code

    store = ReceiptStore(tmp_path / "receipts")
    receipt = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.zeta_utils.listing", toolkit_commit=RECORDED_COMMIT,
                         data="listed /x", toolkit_root=str(tmp_path))
    call = LedgerCall(actor="analyst_worker_0", tool="listing", tool_call_id="t", call_id="c",
                      model_args={}, context={}, ran_args={"folder": "/x"}, args_sha256="0")
    code, args = reproduce_code(receipt, call, store)
    assert code == f"# {receipt.handle}: the ledger names no module and function for this call, so it has no reproduce code"
    assert json.loads(args) == {"folder": "/x"}


def test_reproduce_blocks_run_their_own_commit_in_one_interpreter_and_ignore_uncommitted_edits(
    tmp_path, monkeypatch
):
    """Review 2026-10-27: a second block reused the first block's cached module, and a dirty
    checkout at the stamped commit ran the uncommitted code. Both blocks run in one fresh
    interpreter, as a person runs the page's notebook cells."""
    from auto_research.provenance.calls import LedgerCall
    from auto_research.report.html import reproduce_code

    root = tmp_path / "toolkit"
    (root / "eta_utils").mkdir(parents=True)
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    (root / "eta_utils" / "__init__.py").write_text("")
    impl = root / "eta_utils" / "impl.py"
    commits = []
    for tag in ("v1", "v2"):
        impl.write_text(f"def tag(x):\n    return '{tag}:' + x\n")
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", tag], check=True)
        commits.append(subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip())
    impl.write_text("def tag(x):\n    return 'DIRTY:' + x\n")  # HEAD is v2, the tree is not

    store = ReceiptStore(tmp_path / "receipts")
    call = LedgerCall(actor="analyst_worker_0", tool="t", tool_call_id="t", call_id="c",
                      model_args={}, context={"module": "eta_utils.impl", "fn": "tag"},
                      ran_args={"x": "a"}, args_sha256="0")
    blocks = []
    for commit in commits:
        receipt = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.eta_utils.tag",
                             data="x", toolkit_root=str(root), toolkit_commit=commit)
        blocks.append(reproduce_code(receipt, call, store)[0])
    rerun = tmp_path / "rerun"
    rerun.mkdir()
    assert run_blocks(blocks, cwd=rerun) == ["v1:a", "v2:a"]


def test_a_text_value_is_shown_as_written_and_rounding_keeps_three_digits(tmp_path, run):
    from auto_research.provenance.bindings import display_value

    assert [display_value(v) for v in (9.9996, 999999.7, 0.00099996, 2.48e7, "source1")] == [
        "10.0", "1.00e6", "0.00100", "2.48e7", "source1"]
    store, ledger, _, _ = run
    result = store.mint(source="analyst_worker_0", kind="result", produced_by=FIT, toolkit_commit=RECORDED_COMMIT,
                        data=json.dumps({"region": "source1", "unit": "cm e²", "b_g": 2.48e7}), inputs=[store_read()])
    problems, render = _render(tmp_path, store, ledger, _report(
        abstract=f"Region {{{{{result.handle}#/region}}}} in {{{{{result.handle}#/unit}}}}, "
                 f"B {{{{{result.handle}#/b_g}}}} G."),
        admitted=("analyst_worker_0:r2", result.handle))
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    assert ">source1</button>" in page and ">cm e²</button>" in page and "2.48×10<sup>7</sup>" in page


def test_a_nested_reference_argument_shows_the_value_it_carried(tmp_path):
    from auto_research.report.html import _arguments_html

    store = ReceiptStore(tmp_path / "receipts")
    peer = store.mint(source="analyst_worker_0", kind="result", produced_by=FIT, toolkit_commit=RECORDED_COMMIT,
                      data=json.dumps({"bins": [{"q": 0.25}, {"q": 0.5}]}))
    row = _arguments_html({"bins": [{"$ref": f"{peer.handle}#/bins/1"}]}, store)
    assert "[{&quot;q&quot;: 0.5}]" in row and f"← {peer.handle}#/bins/1" in row


# -- value boxes (row 7): each value and quote in its box, decided from its receipt ---------------


@pytest.fixture
def boxed(tmp_path):
    """Receipts minted through production (``guard_toolkit_call``, ``tests.test_value_boxes``): a
    fit that read a pinned store record and left its threshold to the manifest's default (r1), the
    same fit given a threshold with its reason (r2), a paper the librarian opened, and a listing
    tool's table."""
    from auto_research.guard.receipts import guard_toolkit_call
    from tests.fixtures.reach import close_openers
    from tests.test_value_boxes import FIT_ROLES, RECORD, _fit, _Unit

    unit = _Unit(tmp_path)
    unit.backend.returns["fit"] = FIT_ROLES
    unit.backend.answers["fit"] = lambda sent: {**_fit(sent), "stdout": "fit converged: chi2/dof = 1.8"}
    defaulted = unit.call("fit", {"src": RECORD}).handle
    chosen = unit.call("fit", {"src": RECORD, "threshold": {"value": 2.0, "reason": "the brief's <b>cut</b>"}}).handle
    paper = unit.store.mint(source="lib", kind="paper", produced_by="read_paper", title="Polarized X-rays",
                            data="We measure PD = 4.0 ± 0.2 % in the band.")
    # A listing tool (its whole output declared navigation): where the records are, as a table.
    unit.backend.answers["catalog"] = lambda sent: {"stdout": "obsid,exposure\n0100,20\n0101,30\n"}
    entry = unit.backend.tool_entry
    unit.backend.tool_entry = lambda name: entry(name) if name != "catalog" else type(entry(name))(
        producer="research_toolkit.pkg.catalog", schema={"type": "object", "properties": {}}, module="pkg.lib",
        fn="catalog", returns="navigation")
    out = asyncio.run(guard_toolkit_call(unit.backend, "catalog", {}, unit.scope))
    assert not out.is_error, out.text
    (listing,) = [r.handle for r in unit.store.receipts(kind="result") if r.produced_by.endswith(".catalog")]
    # A tool whose printed text is declared a log, printed as a table.
    unit.backend.returns["logged"] = {"$stdout": "log", "/value": "measured"}
    unit.backend.answers["logged"] = lambda sent: {"stdout": "band,pd\n2-4,3.5\n4-8,4.5\n", "value": 4.0}
    logged = unit.call("logged", {"src": RECORD}).handle
    # A tool whose product is a table it computed from the record.
    unit.backend.returns["tabulate"] = {"$stdout": "measured", "$products": "measured"}
    unit.backend.answers["tabulate"] = lambda sent: {"stdout": "wrote pd.csv", "files": {"pd.csv": "band,pd\n2-4,3.5\n"}}
    unit.call("tabulate", {"src": RECORD})
    try:
        yield unit.store, defaulted, chosen, paper.handle, listing, logged
    finally:
        close_openers()


def _boxed_report(r1, r2, paper, **overrides):
    return _report(**{
        "rationale": f"The fit converged {{{{{r1}}}}}.",
        "abstract": (f"We find kT = {{{{{r1}#/fit/kT}}}} keV with {{{{{r1} \"chi2/dof = 1.8\"}}}}, at the "
                  f"default threshold {{{{{r1}#/$args/threshold}}}} and the chosen {{{{{r2}#/$args/threshold}}}}, "
                  f"against {{{{{paper} \"PD = 4.0 ± 0.2 %\" Table 2}}}}."),
        "sections": [ReviewerSection(heading="Fit", body=f"See {{{{{r1}}}}}.")],
        "key_findings": [f"kT is {{{{{r1}#/fit/kT}}}} keV."], **overrides})


class _Boxes(HTMLParser):
    """Every button the page draws: its class, data-box, aria-label, target and text."""

    def __init__(self):
        super().__init__()
        self.buttons, self._open = [], None

    def handle_starttag(self, tag, attrs):
        if tag == "button":
            self._open = {**dict(attrs), "text": ""}

    def handle_data(self, data):
        if self._open is not None:
            self._open["text"] += data

    def handle_endtag(self, tag):
        if tag == "button" and self._open is not None:
            self.buttons.append(self._open)
            self._open = None


def _pop(page: str, pid: str) -> str:
    """The text of one popover (up to the next popover)."""
    start = page.index(f'<div popover id="{pid}"')
    end = page.find("<div popover", start + 1)
    return page[start:end if end > 0 else len(page)]


def test_each_value_and_quote_is_drawn_in_its_box_and_says_what_the_box_means(tmp_path, boxed):
    store, r1, r2, paper, *_ = boxed
    problems, render = _render(tmp_path, store, tmp_path / "absent.jsonl", _boxed_report(r1, r2, paper),
                               admitted=(r1, r2, paper))
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    scan = _Boxes()
    scan.feed(page)
    drawn = {(b["text"], b.get("data-box")) for b in scan.buttons if "box" in (b.get("class") or "").split()}
    assert drawn == {("1.23", "evidence"), ("chi2/dof = 1.8", "evidence"), ("1.00", "fixed"), ("2.00", "choice"),
                     ("PD = 4.0 ± 0.2 %", "paper")}
    for b in scan.buttons:
        if b.get("data-box"):
            assert b["class"] == f"num box box-{b['data-box']}" and b["aria-label"] == f"{b['data-box']}: {b['text']}"
    pops = {b["text"]: _pop(page, b["popovertarget"]) for b in scan.buttons if b.get("data-box")}
    # Evidence: the store object its chain reaches; fixed: the default and the commit; a choice:
    # who chose it and why (escaped); a paper value: where in the paper.
    assert "Evidence</span> a value a toolkit tool computed from data" in pops["1.23"]
    assert "its chain reaches db raw/obs/0100/evt.fits@v3" in pops["1.23"]
    assert "its chain reaches db raw/obs/0100/evt.fits@v3" in pops["chi2/dof = 1.8"] and "Quoted from" in pops["chi2/dof = 1.8"]
    assert "Fixed</span>" in pops["1.00"] and "the default of argument threshold of fit at commit 0123456789ab" in pops["1.00"]
    assert "Choice</span>" in pops["2.00"] and "chosen by unit_a: the brief&#x27;s &lt;b&gt;cut&lt;/b&gt;" in pops["2.00"]
    assert "Paper</span>" in pops["PD = 4.0 ± 0.2 %"] and "at <code>Table 2</code>" in pops["PD = 4.0 ± 0.2 %"]
    # A whole-receipt cite stays a reference, unboxed.
    cites = [b for b in scan.buttons if b.get("class") == "cite" and b["text"] == f"[{r1}]"]
    assert cites and not any(b.get("data-box") for b in cites)
    # The legend, under the title, names the four boxes and what a number outside a box is (its chips:
    # report_polish P2, test_the_legend_is_four_chips_each_one_line_with_the_full_meanings_disclosed).
    legend = page[page.index('<section class="legend"'):].split("</section>", 1)[0]
    assert all(f'<span class="tag box-{box}">{box.capitalize()}</span>' in legend for box in ("evidence", "choice", "fixed", "paper"))
    assert "A number in the prose outside a box is the writer&#x27;s own text" in legend
    assert page.index('<section class="legend"') < page.index('<section class="abstract')


def test_each_box_colour_is_a_token_for_light_and_both_dark_selectors():
    from auto_research.report.html import _CSS

    blocks = {"light": _CSS.split(":root{", 1)[1].split("}", 1)[0],
              "dark media": _CSS.split('@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){', 1)[1].split("}", 1)[0],
              "dark theme": _CSS.split(':root[data-theme="dark"]{', 1)[1].split("}", 1)[0]}
    for where, block in blocks.items():
        tokens = dict(part.split(":", 1) for part in block.split(";"))
        for box in ("evidence", "choice", "fixed", "paper"):
            assert re.fullmatch(r"#[0-9a-f]{6}", tokens[f"--box-{box}"]), (where, box)
            assert re.fullmatch(r"#[0-9a-f]{6}", tokens[f"--box-{box}-bg"]), (where, box)
    assert blocks["dark media"] == blocks["dark theme"] and blocks["light"] != blocks["dark media"]
    # Each box has its own border style too, so the boxes stay apart without colour.
    styles = {box: re.search(rf"\.box-{box}\{{[^}}]*--bs:(\w+)", _CSS).group(1) for box in ("evidence", "choice", "fixed", "paper")}
    assert len(set(styles.values())) == 4


def test_a_number_written_outside_a_citation_is_text_and_written_markup_draws_no_box(tmp_path, boxed):
    """Ruling 2026-11-28: a plain number is the writer's text, never a box; only the renderer draws one,
    since every written character is escaped. Drives the page's render entry point."""
    from auto_research.report.html import render_html

    store, r1, r2, paper, *_ = boxed
    forged = '<button class="num box box-evidence" data-box="evidence">9.99</button>'
    report = _boxed_report(r1, r2, paper, title=f"About 12 sources {forged}",
                           sections=[ReviewerSection(heading="Fit", body=f"We ran 3 fits. {forged} See {{{{{r1}}}}}.")])
    result = render_html(report, ScopedLookup(store, own_source="rev", admitted=[r1, r2, paper]), tmp_path / "report",
                         run_id="run1", ledger=None)
    assert result.problems == [] and result.errors == []
    page = result.html_path.read_text()
    scan = _Boxes()
    scan.feed(page)
    assert {b["text"] for b in scan.buttons if b.get("data-box")} == {"1.23", "chi2/dof = 1.8", "1.00", "2.00", "PD = 4.0 ± 0.2 %"}
    assert not any(b["text"] in ("12", "3", "9.99") for b in scan.buttons)
    assert "We ran 3 fits. &lt;button class=&quot;num box box-evidence&quot;" in page
    assert "<h1>About 12 sources &lt;button" in page


def test_a_quote_of_a_declared_log_is_refused_on_the_page(tmp_path, boxed):
    """User ruling 1 (2026-11-28): a number quoted from a text a tool declares a log is refused; the
    page says so rather than draw it (the citation checks refuse it first)."""
    from auto_research.report.html import render_html

    store, r1, r2, paper, *_ = boxed
    product = next(r for r in store.receipts(kind="data") if r.call_id == store.get(r1).call_id)
    report = _boxed_report(r1, r2, paper, key_findings=[f'The log says {{{{{product.handle} "chi2 = 3.21"}}}}.'])
    result = render_html(report, ScopedLookup(store, own_source="rev", admitted=[r1, r2, paper, product.handle]),
                         tmp_path / "report", run_id="run1", ledger=None)
    assert result.html_path is None
    assert any(p.startswith(f'key_finding 1: {{{{{product.handle} "chi2 = 3.21"}}}} quotes the log of fit')
               for p in result.problems), result.problems


def test_the_page_check_refuses_a_box_the_renderer_never_draws(tmp_path, boxed):
    store, r1, r2, paper, *_ = boxed
    _, render = _render(tmp_path, store, tmp_path / "absent.jsonl", _boxed_report(r1, r2, paper), admitted=(r1, r2, paper))
    path = render.html.html_path
    good = path.read_text()
    assert check_page(path) == []
    for tamper in ('<span class="num box box-evidence" data-box="evidence">9</span>',
                   '<button type="button" class="num box box-evidence" data-box="choice">9</button>',
                   '<button type="button" class="num box box-evidence box-choice" data-box="evidence">9</button>',
                   '<button type="button" class="num box" data-box="measured">9</button>'):
        path.write_text(good.replace("</main>", tamper + "</main>"))
        assert any("a box the renderer never draws" in e for e in check_page(path)), tamper


@pytest.mark.parametrize("view", ["html", "tex"])
def test_a_table_receipt_from_a_listing_tool_is_refused(tmp_path, boxed, view):
    """A tool whose manifest declares its whole output a listing (``returns: "navigation"``) shows
    where records are; its receipt is no evidence (``is_evidence``), so no table stands on it."""
    from auto_research.report.html import render_html
    from auto_research.report.render import render_report

    store, r1, r2, paper, listing, _ = boxed
    report = _boxed_report(r1, r2, paper, tables=[ReviewerTable(caption="Observations", receipt=listing)])
    lookup = ScopedLookup(store, own_source="rev", admitted=[r1, r2, paper, listing])
    if view == "html":
        problems = render_html(report, lookup, tmp_path / "report", run_id="run1", ledger=None).problems
    else:
        problems = render_report(report, lookup, tmp_path / "report", run_id="run1").problems
    assert any(f"Table 1 cites {listing}, a listing a tool returned" in p for p in problems), problems


def test_a_value_no_box_holds_is_shown_unboxed_with_the_reason(tmp_path, boxed):
    """A citation ``box_of`` gives no box (here a list, not one value) is drawn as it reads, never in
    a box's colours, and its popover says why it has none."""
    from auto_research.report.html import render_html

    store, r1, r2, paper, *_ = boxed
    report = _boxed_report(r1, r2, paper, key_findings=[f"The rows are {{{{{r1}#/rows}}}}."])
    result = render_html(report, ScopedLookup(store, own_source="rev", admitted=[r1, r2, paper]),
                         tmp_path / "report", run_id="run1", ledger=None)
    assert result.problems == [] and result.errors == []
    page = result.html_path.read_text()
    scan = _Boxes()
    scan.feed(page)
    (rows,) = [b for b in scan.buttons if b["text"].startswith("[{")]
    assert rows["class"] == "num" and "data-box" not in rows and "aria-label" not in rows
    assert f"No box: {r1}#/rows is not one value." in _pop(page, rows["popovertarget"])


@pytest.mark.parametrize("view", ["html", "tex"])
def test_a_table_receipt_whose_text_is_a_declared_log_is_refused(tmp_path, boxed, view):
    """User ruling 1 (2026-11-28) refuses a number quoted from a declared log; a table typeset from
    that log is the same numbers at once (review 7, F1)."""
    from auto_research.report.html import render_html
    from auto_research.report.render import render_report

    store, r1, r2, paper, _, logged = boxed
    report = _boxed_report(r1, r2, paper, tables=[ReviewerTable(caption="PD per band", receipt=logged)])
    lookup = ScopedLookup(store, own_source="rev", admitted=[r1, r2, paper, logged])
    if view == "html":
        problems = render_html(report, lookup, tmp_path / "report", run_id="run1", ledger=None).problems
    else:
        problems = render_report(report, lookup, tmp_path / "report", run_id="run1").problems
    assert any(f"Table 1 cites {logged}, the log of logged" in p for p in problems), problems


def _png(path: Path) -> Path:
    import struct
    import zlib

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")) + chunk(b"IEND", b""))
    return path


@pytest.mark.parametrize("view", ["html", "tex"])
def test_a_value_a_table_and_a_figure_computed_only_from_choices_are_drawn_as_choices(tmp_path, view):
    """User ruling 6 (2026-11-28): a value a tool computed only from chosen inputs, and a table and a
    figure it made from them, are in the choice box, the popover saying "computed by <tool> from chosen inputs";
    the legend of both views says a choice is not from data; a value read from a file the store did
    not hand out stays evidence that reaches no store object (the lineage job refuses it)."""
    from auto_research.report.html import render_html
    from auto_research.report.render import _anchor, latex_escape, render_report
    from datetime import datetime, timezone

    from auto_research.provenance import sha256_file
    from auto_research.schemas.artifacts import FigureRef
    from tests.test_value_boxes import _Unit

    def answer(sent):
        png = _png(Path(sent["out_dir"]) / "curve.png")
        figure = FigureRef(path=png, caption="Model curve", mime_type="image/png", produced_by="model",
                           created_at=datetime.now(timezone.utc), sha256=sha256_file(png))
        return {"stdout": "flux = 4.25", "flux": 4.25, "files": {"curve.csv": "e,flux\n1,4.25\n"},
                "figures": [figure.model_dump(mode="json")]}

    unit = _Unit(tmp_path)
    try:
        unit.backend.returns["model"] = {"$stdout": "measured", "$products": "measured", "/flux": "measured"}
        unit.backend.answers["model"] = answer
        called = unit.call("model", {"threshold": {"value": 2.0, "reason": "the brief's cut"}})
        model = called.handle
        (table,) = unit.products(called)
        (plot,) = [r for r in unit.store.receipts(kind="figure") if r.call_id == called.call_id]
        loose = unit.cwd / "loose.csv"
        loose.write_text("a,b\n1,2\n", encoding="utf-8")
        on_file = unit.call("model", {"csv_path": str(loose)}).handle
    finally:
        close_openers()
    store = unit.store
    report = _report(rationale="r", abstract=f"The model gives {{{{{model}#/flux}}}} and {{{{{on_file}#/flux}}}}.",
                     sections=[ReviewerSection(heading="Model", body="Text.")], key_findings=["Found."],
                     tables=[ReviewerTable(caption="Model curve", receipt=table.handle)], figures=[plot.handle])
    lookup = ScopedLookup(store, own_source="rev", admitted=[model, on_file, table.handle, plot.handle])
    choices = "not from data: a value someone chose (what a call was given, the request&#x27;s words), or one a tool computed only from choices"
    if view == "html":
        result = render_html(report, lookup, tmp_path / "report", run_id="run1", ledger=None)
        page = result.html_path.read_text()
        scan = _Boxes()
        scan.feed(page)
        drawn = {b["text"]: b for b in scan.buttons if b.get("data-box") or b["text"] == "4.25"}
        values = [b for b in scan.buttons if b["text"] == "4.25"]
        assert [b.get("data-box") for b in values] == ["choice", "evidence"]
        pop = _pop(page, values[0]["popovertarget"])
        assert f"Choice</span> {choices}: computed by model from chosen inputs" in pop
        assert "its chain reaches no store object" in _pop(page, values[1]["popovertarget"])
        shown = drawn[f"[{table.handle}]"]
        assert shown["data-box"] == "choice"
        assert "written by model from chosen inputs" in _pop(page, shown["popovertarget"])
        figure = drawn[f"[{plot.handle}]"]
        assert figure["data-box"] == "choice"
        assert "drawn by model from chosen inputs" in _pop(page, figure["popovertarget"])
        assert choices in page[page.index('<section class="legend"'):]
    else:
        result = render_report(report, lookup, tmp_path / "report", run_id="run1")
        tex = result.tex_path.read_text()
        assert "The model gives \\arChoice{4.25} and \\arEvidence{4.25}." in tex
        for handle in (table.handle, plot.handle):
            assert f"\\arChoice{{\\protect\\hyperlink{{{_anchor(handle)}}}{{[{latex_escape(handle)}]}}}}" in tex
        assert "not from data: a value someone chose (what a call was given, the request's words), or one a " \
               "tool computed only from choices" in tex


@pytest.mark.parametrize("view", ["html", "tex"])
def test_a_table_and_a_figure_shown_from_their_receipts_carry_their_box(tmp_path, boxed, view):
    """Main's call D2: a table or figure a report shows from its receipt carries its box like a value
    (evidence, with the store object its chain reaches), while a figure no toolkit drew carries none."""
    from auto_research.report.html import render_html
    from auto_research.report.render import _anchor, latex_escape, render_report

    store, r1, r2, paper, *_ = boxed
    (table,) = [r for r in store.receipts(kind="data") if str(r.path).endswith("pd.csv")]
    plot = store.mint(source="unit_a", kind="figure", produced_by="research_toolkit.pkg.plot", toolkit_commit=RECORDED_COMMIT,
                      path=_png(tmp_path / "plot.png"), caption="PD vs E", mime_type="image/png", parents=[r1])
    parsed = store.mint(source="lib", kind="figure", produced_by="docling", path=_png(tmp_path / "paper.png"),
                        caption="Paper figure", mime_type="image/png")
    report = _boxed_report(r1, r2, paper, tables=[ReviewerTable(caption="PD per band", receipt=table.handle)],
                           figures=[plot.handle, parsed.handle])
    lookup = ScopedLookup(store, own_source="rev", admitted=[r1, r2, paper, table.handle, plot.handle, parsed.handle])
    if view == "html":
        result = render_html(report, lookup, tmp_path / "report", run_id="run1", ledger=None)
        assert result.problems == [] and result.errors == []
        page = result.html_path.read_text()
        scan = _Boxes()
        scan.feed(page)
        refs = {b["text"]: b for b in scan.buttons if b.get("class", "").startswith("cite") and b["text"] in (
            f"[{table.handle}]", f"[{plot.handle}]", f"[{parsed.handle}]")}
        for handle in (table.handle, plot.handle):
            b = refs[f"[{handle}]"]
            assert (b["class"], b["data-box"], b["aria-label"]) == ("cite box box-evidence", "evidence", f"evidence: {handle}")
            assert "its chain reaches db raw/obs/0100/evt.fits@v3" in _pop(page, b["popovertarget"])
        assert refs[f"[{parsed.handle}]"]["class"] == "cite" and "data-box" not in refs[f"[{parsed.handle}]"]
    else:
        result = render_report(report, lookup, tmp_path / "report", run_id="run1")
        assert result.problems == []
        tex = result.tex_path.read_text()
        for handle in (table.handle, plot.handle):
            assert f"\\arEvidence{{\\protect\\hyperlink{{{_anchor(handle)}}}{{[{latex_escape(handle)}]}}}}" in tex
        assert f"\\protect\\hyperlink{{{_anchor(parsed.handle)}}}{{[{latex_escape(parsed.handle)}]}}" in tex
        assert f"\\arEvidence{{\\protect\\hyperlink{{{_anchor(parsed.handle)}}}" not in tex


@pytest.mark.xfail(strict=True, reason="report_marks R1: the page still draws a letter before each box and tag")
def test_no_letter_is_drawn_before_a_box_or_a_class_tag():
    """User ruling 2026-12-17 (retiring main's call D1): no E, C, F, P before a boxed value, a boxed
    reference or a class tag (popover, legend), so the report reads as prose; each box keeps its
    colour, tint and border style, which tell the classes apart without colour, and the popover and
    the legend name the class in a word (``test_each_value_and_quote_is_drawn_in_its_box_and_says_what_the_box_means``'s
    "Evidence</span>", the legend's chips)."""
    from auto_research.report.html import _CSS

    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", _CSS)
    assert [sel.strip() for sel, _ in rules if "::before" in sel and re.search(r"\.(box|tag)\b", sel)] == []
    for box, style in (("evidence", "solid"), ("choice", "dashed"), ("fixed", "dotted"), ("paper", "double")):
        assert f".box-{box}{{--b:var(--box-{box});--bb:var(--box-{box}-bg);--bs:{style}}}" in _CSS


# -- the page's look (module report_polish, rows P1–P6; main's rulings 2026-12-08) ---------------------
# Structure and escaping only, never pixels; the popover's place on screen is the browser test's
# (tests/test_report_html_browser.py).

THEME = Path(__file__).resolve().parents[1] / "ui" / "theme" / "theme.css"
#: The agent map's tokens the page uses under the same names (ui/theme/README.md): one look.
SHARED_TOKENS = ("background", "foreground", "card", "popover", "muted", "muted-foreground", "border", "ring",
                 "destructive", *(f"box-{b}{bg}" for b in ("evidence", "choice", "fixed", "paper") for bg in ("", "-bg")))


def _tokens(block: str) -> dict[str, str]:
    return {name: value.strip() for name, value in re.findall(r"--([\w-]+):\s*([^;}]+)", block)}


def _css_block(css: str, opener: str) -> str:
    """The body of the block ``opener`` opens (``opener`` ends with ``{``), braces matched."""
    start = css.index(opener) + len(opener)
    depth, end = 1, start
    while depth:
        depth += {"{": 1, "}": -1}.get(css[end], 0)
        end += 1
    return css[start:end - 1]


def _toolkit_name(store, handle: str) -> str:
    receipt = store.get(handle)
    return receipt.toolkit or receipt.produced_by.split(".", 1)[0]


def test_the_pages_colours_radius_and_fonts_are_the_agent_maps_tokens():
    """One look with the agent map: every token the page shares with ``ui/theme/theme.css`` holds the
    theme's value, light (`:root`) and dark (both dark selectors, against the theme's `.dark`), and the
    fonts are the theme's stacks (system fonts only: the report's CSP loads no font)."""
    from auto_research.report.html import _CSS

    theme = THEME.read_text(encoding="utf-8")
    light = _tokens(_css_block(theme, ":root {"))
    dark = _tokens(_css_block(theme, "\n.dark {"))
    fonts = _tokens(_css_block(theme, "@theme inline {"))
    page_light = _tokens(_css_block(_CSS, ":root{"))
    for selector in ('@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){', ':root[data-theme="dark"]{'):
        page_dark = _tokens(_css_block(_CSS, selector))
        assert {n: page_dark.get(n) for n in SHARED_TOKENS} == {n: dark[n] for n in SHARED_TOKENS}, selector
    assert {n: page_light.get(n) for n in (*SHARED_TOKENS, "radius")} == {n: light[n] for n in (*SHARED_TOKENS, "radius")}
    assert {n: page_light.get(n) for n in ("font-sans", "font-mono")} == {n: fonts[n] for n in ("font-sans", "font-mono")}
    assert re.search(r"^body\{[^}]*var\(--font-sans\)", _CSS, re.M) and "@font-face" not in _CSS and "Georgia" not in _CSS


def test_the_page_reads_header_abstract_findings_card_then_the_sections(tmp_path, run):
    """Main's D3: the key findings sit in a card right under the abstract (the HTML only), as the one
    generic card a runtime-drawn section reuses (module retire's RT5)."""
    from auto_research.report.html import _CSS

    store, ledger, _, _ = run
    problems, render = _render(tmp_path, store, ledger, _report())
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    assert re.search(r'<header class="head">.*?<h1>Cyg X-1 polarization</h1>.*?<code>run1</code>.*?</header>', page, re.S)
    marks = ('<header class="head">', '<section class="abstract lead">', '<section class="card findings">', "<h2>Fit</h2>")
    assert [page.index(m) for m in marks] == sorted(page.index(m) for m in marks)
    card = page[page.index('<section class="card findings">'):].split("</section>", 1)[0]
    assert "<h2>Key findings</h2><ul><li>" in card and card.count("<li>") == 1
    assert page.count("<h2>Key findings</h2>") == 1
    assert re.search(r"(?:^|\})\.card\{[^}]+\}", _CSS, re.M)


def test_the_page_prints_without_its_popovers_and_controls():
    from auto_research.report.html import _CSS

    printed = _css_block(_CSS, "@media print{")
    assert re.search(r"\[popover\][^{]*\{[^}]*display:none", printed)
    assert re.search(r"button\.copy[^{]*\{[^}]*display:none", printed)


def test_the_legend_is_four_chips_each_one_line_with_the_full_meanings_disclosed(tmp_path, boxed):
    """Main's D4: each box a chip with its one-line meaning (``BOX_SHORT``, the page only), the full
    meanings under "What the boxes mean", the typed-number line kept."""
    from html import escape as esc

    from auto_research.provenance.boxes import Box
    from auto_research.report.html import BOX_SHORT
    from auto_research.report.render import BOX_MEANING

    assert BOX_SHORT == {Box.EVIDENCE: "computed by a toolkit tool from stored data",
                         Box.CHOICE: "chosen, not measured from data", Box.FIXED: "a tool's default or constant",
                         Box.PAPER: "attributed to a paper: check the PDF"}
    store, r1, r2, paper, *_ = boxed
    problems, render = _render(tmp_path, store, tmp_path / "absent.jsonl", _boxed_report(r1, r2, paper),
                               admitted=(r1, r2, paper))
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    legend = page[page.index('<section class="legend"'):].split("</section>", 1)[0]
    chips = re.findall(r'<li class="chip"><span class="tag box-(\w+)">(\w+)</span> <span class="short">([^<]*)</span></li>',
                       legend)
    assert chips == [(b.value, b.value.capitalize(), esc(BOX_SHORT[b])) for b in Box]
    more = legend[legend.index('<details class="legend-more"><summary>What the boxes mean</summary>'):]
    assert all(esc(BOX_MEANING[b]) in more for b in Box)
    assert "A number in the prose outside a box is the writer&#x27;s own text." in legend
    assert page.index('<section class="legend"') < page.index('<section class="abstract')


def test_a_box_chip_has_tabular_figures_and_a_keyboard_focus_ring():
    from auto_research.report.html import _CSS

    assert re.search(r"button\.num[^{]*\{[^}]*font-variant-numeric:tabular-nums", _CSS)
    assert re.search(r"button[^{]*:focus-visible[^{]*\{[^}]*outline:", _CSS)


def test_a_values_popover_steps_from_the_value_back_to_the_store_object(tmp_path, run):
    """Main's D5 (b): the popover reads value → tool (short name, commit, environment, arguments on one
    line, its copy button) → its inputs → the earlier tool → the store object (key, version, short
    hash); the full chain one click away; written text escaped; no host path but in the copy code."""
    store, ledger, root, _ = run
    problems, render = _render(tmp_path, store, ledger, _report())
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    scan = _Boxes()
    scan.feed(page)
    quote = next(b for b in scan.buttons if b.get("data-box") == "evidence" and b["text"] == "PD = 4.02 ± 0.21 %")
    pop = _pop(page, quote["popovertarget"])
    steps = re.findall(r'<li class="step (\w+)', pop)
    assert steps[0] == "value" and steps[1] == "tool" and steps[-1] == "store" and steps.count("tool") == 2
    tk = _toolkit_name(store, "analyst_worker_0:r2")
    assert re.findall(r'<div class="tname">([^<]*)</div>', pop) == [f"{tk} · tk.fit", f"{tk} · tk.load"]
    fit_step = pop[pop.index('<li class="step tool'):]
    fit_step = fit_step[:fit_step.index('<li class="step', 1)]
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert f"<code>{head[:12]}</code>" in fit_step
    assert '<div class="argline">' in fit_step and "&lt;b&gt;tbabs&lt;/b&gt;" in fit_step and "spectrum.csv" in fit_step
    assert fit_step.count('data-code="') == 1 and pop.count('data-code="') == 1  # the cited step's copy button only
    data = re.search(r'<li class="step data">(.*?)</li>', pop, re.S).group(1)
    assert "spectrum.csv" in data and "analyst_worker_0:d1" in data
    stored = re.search(r'<li class="step store">(.*?)</li>', pop, re.S).group(1)
    assert "demo/rows/s1/product.csv" in stored and "<code>v1</code>" in stored and re.search(r"<code>[0-9a-f]{12}</code>", stored)
    assert f'class="more" popovertarget="{_pid("analyst_worker_0:r2")}"' in pop
    assert str(root.resolve()) not in re.sub(r'data-code="[^"]*"', "", pop)


def test_the_full_chain_is_the_same_steps_with_arguments_hashes_and_each_tools_copy_button(tmp_path, run):
    store, ledger, root, _ = run
    problems, render = _render(tmp_path, store, ledger, _report())
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    chain = _pop(page, _pid("analyst_worker_0:r2"))
    assert 'class="zchain"' not in chain and '<ol class="steps full">' in chain
    tk = _toolkit_name(store, "analyst_worker_0:r2")
    assert re.findall(r'<div class="tname">([^<]*)</div>', chain) == [f"{tk} · tk.fit", f"{tk} · tk.load"]
    assert chain.count('data-code="') == 2 and chain.count('<details class="verify">') == 2
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert f"toolkit commit <code>{head}</code>" in chain and f"<code>{root.resolve()}</code>" in chain
    assert re.search(r'<span class="out final">analyst_worker_0:r2\b', chain)
    assert re.search(r'<li class="step store">.*?demo/rows/s1/product\.csv', chain, re.S)


def test_a_tool_reads_by_its_toolkit_and_name_and_its_host_path_only_in_the_detail(tmp_path, run):
    """Main's D7 (look only): the page names a tool ``<toolkit> · <package>.<function>``; the toolkit's
    root path is printed only inside a disclosed detail and in the copy code."""
    store, ledger, root, _ = run
    problems, render = _render(tmp_path, store, ledger, _report())
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    shown = re.sub(r"<details.*?</details>", "", re.sub(r'data-code="[^"]*"', "", page), flags=re.S)
    tk = _toolkit_name(store, "analyst_worker_0:r2")
    assert f"{tk} · tk.fit" in shown and str(root.resolve()) not in shown
    assert str(root.resolve()) in re.sub(r'data-code="[^"]*"', "", page)  # still one click away


def test_a_figure_sits_on_a_plate_and_tables_align_their_numbers(tmp_path, boxed):
    from auto_research.report.html import _CSS, render_html

    store, r1, r2, paper, *_ = boxed
    (table,) = [r for r in store.receipts(kind="data") if str(r.path).endswith("pd.csv")]
    plot = store.mint(source="unit_a", kind="figure", produced_by="research_toolkit.pkg.plot", toolkit_commit=RECORDED_COMMIT,
                      path=_png(tmp_path / "plot.png"), caption="PD vs <E>", mime_type="image/png", parents=[r1])
    report = _boxed_report(r1, r2, paper, tables=[ReviewerTable(caption="PD per band", receipt=table.handle)],
                           figures=[plot.handle])
    lookup = ScopedLookup(store, own_source="rev", admitted=[r1, r2, paper, table.handle, plot.handle])
    result = render_html(report, lookup, tmp_path / "report", run_id="run1", ledger=None)
    assert result.problems == [] and result.errors == []
    page = result.html_path.read_text()
    assert re.search(r'<figure class="fig"><div class="plate"><img src="data:image/png;base64,[^"]+" alt="PD vs &lt;E&gt;">'
                     r'</div><figcaption><span class="label">Figure 1.</span> PD vs &lt;E&gt; <button', page)
    assert re.search(r"\.plate\{[^}]*background:#fff", _CSS)
    assert '<figcaption><span class="label">Table 1.</span> PD per band' in page
    assert "<td>2-4</td><td class=\"n\">3.5</td>" in page


def test_the_provenance_table_fits_and_each_handle_opens_its_chain(tmp_path, run):
    from auto_research.report.html import _CSS, _aid

    store, ledger, root, _ = run
    problems, render = _render(tmp_path, store, ledger, _report())
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    section = page[page.index('<section class="provenance">'):].split("</section>", 1)[0]
    assert '<table class="prov">' in section
    handle = "analyst_worker_0:r2"
    row = re.search(rf'<tr id="{_aid(handle)}">(.*?)</tr>', section, re.S).group(1)
    assert (f'<button type="button" class="cite" popovertarget="{_pid(handle)}" popovertargetaction="show">'
            f"{handle}</button>") in row
    assert f"{_toolkit_name(store, handle)} · tk.fit" in row
    assert row.index("<details") < row.index(str(root.resolve())) and store.get(handle).sha256 in row
    assert re.search(r"table\.prov\{[^}]*table-layout:fixed", _CSS)


# -- the stateless review's findings (logs/dev/reviews/report_polish.md) ---------------------------------


def test_a_given_value_stops_at_its_call_while_an_evidence_value_steps_back_to_the_store(tmp_path, boxed):
    """Review F2: a choice or fixed value did not come from what its chain read, so its popover's steps
    stop at the call it was given to; an evidence value's go on to the store object (F9: a call the
    ledger did not rebuild says so on its step; F3: each step names what it made; F11: a dialog named
    by its box and value)."""
    store, r1, r2, paper, *_ = boxed
    problems, render = _render(tmp_path, store, tmp_path / "absent.jsonl", _boxed_report(r1, r2, paper),
                               admitted=(r1, r2, paper))
    assert problems == [] and render.html_errors == []
    page = render.html.html_path.read_text()
    scan = _Boxes()
    scan.feed(page)
    boxes = {(b["text"], b["data-box"]): _pop(page, b["popovertarget"]) for b in scan.buttons if b.get("data-box")}
    for given in (("2.00", "choice"), ("1.00", "fixed")):
        assert re.findall(r'<li class="step (\w+)', boxes[given]) == ["value", "tool"], given
    evidence = boxes[("1.23", "evidence")]
    assert re.findall(r'<li class="step (\w+)', evidence)[-1] == "store"
    assert "arguments: not rebuilt from the ledger" in evidence and f'<div class="outs">made {r1}' in evidence
    assert '<div popover id="' in evidence and 'role="dialog" aria-label="evidence: 1.23"' in evidence


def test_a_ref_input_names_its_result_once_and_only_a_path_is_cut_to_its_file_name():
    """Review F7 and F8: a result passed by ``$ref`` reads once; on a step's argument line a path the
    call read, or an absolute one, shows its file name, any other string as written."""
    from auto_research.report.html import _argument_line, _made_step

    assert _made_step("unit_a:r1", "unit_a:r1", {}, ref=True).count("unit_a:r1") == 1
    line = _argument_line({"date": "2024/03/01", "ratio": "1/3", "table": "/runs/x/w0/rows.csv",
                           "read": "inputs/cal.txt"}, None, {"inputs/cal.txt"})
    assert "2024/03/01" in line and "1/3" in line and "= rows.csv" in line and "= cal.txt" in line

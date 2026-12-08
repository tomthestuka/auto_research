"""Screenshots of report.html for the look (module report_polish): a fixture report or a given one.

    PYTHONPATH=<checkout>/src:<checkout> python scripts/report_look.py [--page <report.html>] [--out DIR]

Without ``--page`` it renders a realistic fixture report through production: a worker's loop runs three chained
toolkit calls (a pinned store object read, a fit taking the product by ``$ref`` with a chosen threshold, a plot
taking the fit by ``$ref`` that writes a real PNG and a table), with the fake tool process and store records of
``tests/doubles.py``; a paper receipt; then the reviewer's ``turn_end`` check (``ReviewerRender``) renders the page,
citing evidence, choice, fixed and paper values. The fixture's toolkit, receipts and ledger go under ``DIR/fixture``.
Then Playwright's Chromium shoots the page at 1440 and 1024 wide in light and dark (full page), a value's open
popover and the full chain behind it (each light and dark), the popover at 390 wide, and prints the page to PDF.
``DIR`` defaults to ``logs/dev/report-look/<UTC stamp>/``. Needs matplotlib and Playwright's Chromium.
"""


import asyncio
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from auto_research.agents.react import SandboxToolProvider
from auto_research.agents.reviewer_tools import ReviewerRender, reviewer_turn_problems
from auto_research.agents.roles import AnalystAgent
from auto_research.models import ModelResponse, ToolCall
from auto_research.monitor.events import RunMonitor
from auto_research.provenance import ReceiptStore, ScopedLookup, sha256_file
from auto_research.schemas.artifacts import FigureRef
from auto_research.schemas.review import ReviewerReport, ReviewerSection, ReviewerTable
from tests.doubles import FakeRegistry, FakeSandbox, StoreRecordsStandIn
from tests.fixtures.reach import close_openers, opener_for
from tests.fixtures.store_records import RECORD_SCHEMA

LOAD, FIT, PLOT = "research_toolkit.ixpe_utils.load_events", "research_toolkit.ixpe_utils.fit_polarization", \
    "research_toolkit.ixpe_utils.plot_pd_energy"
RECORD = {"store": "db", "bucket": "raw", "key": "ixpe/01002901/event_l2/ixpe01002901_det1_evt2_v01.fits",
          "version_id": "3HL4kqtJlcpXroDTDmJ+rmSpXd3dIbrHY"}
SRC = "analyst_spectra"


class _Model:
    def __init__(self, calls):
        self._calls = list(calls)

    async def call(self, messages, **kwargs):
        return ModelResponse(tool_calls=[self._calls.pop(0)]) if self._calls else ModelResponse(content="done")


def _png(path: Path) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    e = [2.5, 3.5, 4.5, 5.5, 6.5, 7.5]
    pd = [3.1, 3.6, 4.0, 4.4, 4.9, 5.3]
    err = [0.5, 0.4, 0.4, 0.5, 0.7, 0.9]
    fig, ax = plt.subplots(figsize=(6.4, 3.6), dpi=150)
    ax.errorbar(e, pd, yerr=err, fmt="o", color="#0a7d33", capsize=3)
    ax.set_xlabel("Energy (keV)")
    ax.set_ylabel("Polarization degree (%)")
    ax.grid(alpha=.3)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return path


def fixture(out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    root = out / "research_toolkit"
    root.mkdir(exist_ok=True)
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
    if not (root / ".git").exists():
        subprocess.run([*git, "init", "-q"], check=True)
        (root / "ixpe_utils.py").write_text("# the toolkit as committed\n")
        subprocess.run([*git, "add", "ixpe_utils.py"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
    work = out / SRC
    work.mkdir(exist_ok=True)

    def tool(module, fn, args):
        if "subject" in args:
            Path(args["out_path"]).write_text("energy,counts\n2.5,10234\n3.5,8120\n")
            return {"exit_code": 0, "stdout": f"wrote {args['out_path']}",
                    "products": [{"path": args["out_path"], "caption": "Level-2 events, source region"}]}
        if "csv_path" in args:
            return {"exit_code": 0, "stdout": "PD = 4.02 ± 0.21 %\nPA = -12.3 ± 1.5 deg\nchi2/dof = 1.08",
                    "fit": {"pd": 4.02, "pa": -12.3, "norm": 1.0}, "threshold": 2.0}
        png = _png(Path(args["out_dir"]) / "pd_energy.png")
        csv = Path(args["out_dir"]) / "pd_bands.csv"
        csv.write_text("band (keV),PD (%),PA (deg)\n2-4,3.4,-11.8\n4-6,4.2,-12.6\n6-8,5.1,-13.0\n")
        fig = FigureRef(path=png, caption="Polarization degree against energy", mime_type="image/png",
                        produced_by="plot_pd_energy", created_at=datetime.now(timezone.utc), sha256=sha256_file(png))
        return {"exit_code": 0, "stdout": "wrote pd_energy.png, pd_bands.csv",
                "products": [{"path": str(csv), "caption": "PD and PA per band"}],
                "figures": [fig.model_dump(mode="json")]}

    store = ReceiptStore(out / "receipts")
    ledger = out / "monitor.jsonl"
    registry = FakeRegistry(
        known={LOAD, FIT, PLOT}, mcp=set(),
        schema={"properties": {"subject": {"kind": "setting"}, "out_path": {"kind": "output", "shape": "file"},
                               "out_dir": {"kind": "output", "shape": "folder"},
                               "csv_path": {"kind": "path"}, "threshold": {"kind": "parameter", "default": 1.0},
                               "model": {"kind": "setting"}, "fit": {"kind": "data"}, "src": RECORD_SCHEMA}},
        returns={"$stdout": "measured", "$products": "measured", "/fit": "measured", "/fit/norm": "constant",
                 "/threshold": {"role": "echo", "of": "threshold"}})
    registry._root = root
    sandbox = FakeSandbox(tool_fn=tool)
    tools = SandboxToolProvider(registry, sandbox, cwd=work, receipts=store, receipt_source=SRC,
                                opener=opener_for(out), store_records=StoreRecordsStandIn(held=[RECORD]))
    worker = AnalystAgent(model=_Model([
        ToolCall(id="c1", name=LOAD, arguments={"subject": "Cyg X-1", "out_path": "events.csv", "src": dict(RECORD)}),
        ToolCall(id="c2", name=FIT, arguments={"csv_path": {"$ref": f"{SRC}:d1"}, "model": "tbabs*polconst*powerlaw",
                                               "threshold": {"value": 2.0, "reason": "the brief's 2 keV lower edge"}}),
        ToolCall(id="c3", name=PLOT, arguments={"fit": {"$ref": f"{SRC}:r2#/fit"}, "out_dir": "plots"}),
    ]), prompt="p", monitor=RunMonitor(chatter=10, jsonl_path=ledger))
    worker.agent_key = SRC
    try:
        asyncio.run(worker._react(seed_messages=[], tools=tools, action="analyze", cap=10))
    finally:
        close_openers()
    for r in store.receipts():
        print(r.handle, r.kind, r.produced_by, r.caption or "", file=sys.stderr)
    paper = store.mint(source="lib", kind="paper", produced_by="read_paper",
                       title="Krawczynski et al. 2022, Polarized X-rays constrain the disk-jet geometry in Cyg X-1",
                       data="We measure PD = 4.0 ± 0.2 % in the 2-8 keV band.", ids={"arxiv": "2206.09972"})
    r2 = f"{SRC}:r2"
    figs = [r.handle for r in store.receipts(kind="figure")]
    tables = [r.handle for r in store.receipts(kind="data") if str(r.path).endswith("pd_bands.csv")]
    report = ReviewerReport(
        accepted=True, rationale=f"The fit converged {{{{{r2}}}}}.",
        title="Cyg X-1: X-ray polarization in the hard state",
        abstract=(f"We find a polarization degree of {{{{{r2}#/fit/pd}}}} % at an angle of {{{{{r2}#/fit/pa}}}} deg, "
                  f"fitting from the chosen {{{{{r2}#/$args/threshold}}}} keV edge, with the normalisation held at "
                  f"{{{{{r2}#/fit/norm}}}}. The degree agrees with "
                  f"{{{{{paper.handle} \"PD = 4.0 ± 0.2 %\" Section 3}}}}."),
        sections=[
            ReviewerSection(heading="Data and reduction", body=(
                f"The level-2 events were read from the store and reduced to a spectrum {{{{{SRC}:r1}}}}.\n\n"
                "- Source region: a 60 arcsec circle.\n- Background: an annulus, 150 to 300 arcsec.")),
            ReviewerSection(heading="Polarization fit", body=(
                f"The fit of the 2-8 keV Stokes spectra gives {{{{{r2}#/fit/pd}}}} % with {{{{{r2} \"chi2/dof = 1.08\"}}}}. "
                f"The degree rises with energy (Figure 1, Table 1).")),
        ],
        key_findings=[f"PD = {{{{{r2}#/fit/pd}}}} %, rising with energy.",
                      f"PA = {{{{{r2}#/fit/pa}}}} deg, aligned with the radio jet."],
        figures=figs, tables=[ReviewerTable(caption="PD and PA per band", receipt=tables[0])])
    admitted = [r.handle for r in store.receipts()]
    lookup = ScopedLookup(store, own_source="rev", admitted=admitted)
    render = ReviewerRender(report_dir=out / "report", run_id="32814459-look", formats=("html",), ledger=ledger)
    problems = reviewer_turn_problems(report, lookup=lookup, render=render)
    assert problems == [] and render.html_errors == [], (problems, render.html_errors)
    return render.html.html_path


def shoot(page_path: Path, out: Path) -> None:
    """Full pages at 1440 and 1024 wide, light and dark; the first evidence value's popover opened from the
    keyboard (its window and the popover alone) and the full chain behind it; the popover at 390 wide; a print."""
    from playwright.sync_api import sync_playwright

    out.mkdir(parents=True, exist_ok=True)

    def open_value(page):
        box = page.locator("main button.num.box-evidence").first
        box.scroll_into_view_if_needed()
        page.evaluate("b => window.scrollBy(0, b.getBoundingClientRect().top - innerHeight / 4)", box.element_handle())
        box.focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(250)
        return page.locator("[popover]:popover-open").last

    with sync_playwright() as p:
        browser = p.chromium.launch()
        for scheme in ("light", "dark"):
            for width in (1440, 1024):
                ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme,
                                          device_scale_factor=2 if width == 1440 else 1)
                page = ctx.new_page()
                page.goto(page_path.as_uri())
                page.screenshot(path=str(out / f"page-{width}-{scheme}.png"), full_page=True)
                if width == 1440:
                    value = open_value(page)
                    page.screenshot(path=str(out / f"popover-value-{scheme}.png"))
                    value.screenshot(path=str(out / f"popover-value-el-{scheme}.png"))
                    more = value.locator("button.more")
                    if more.count():
                        more.click()
                        page.wait_for_timeout(250)
                        page.screenshot(path=str(out / f"popover-chain-{scheme}.png"))
                        page.locator("[popover]:popover-open").last.screenshot(
                            path=str(out / f"popover-chain-el-{scheme}.png"))
                ctx.close()
            ctx = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme=scheme, device_scale_factor=2)
            page = ctx.new_page()
            page.goto(page_path.as_uri())
            open_value(page)
            page.screenshot(path=str(out / f"popover-390-{scheme}.png"))
            ctx.close()
        ctx = browser.new_context(color_scheme="light")
        page = ctx.new_page()
        page.goto(page_path.as_uri())
        page.emulate_media(media="print")
        page.pdf(path=str(out / "print.pdf"))
        browser.close()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--page", type=Path, help="an existing report.html to shoot (default: the fixture's)")
    parser.add_argument("--out", type=Path, help="where the shots go (default: logs/dev/report-look/<UTC stamp>/)")
    args = parser.parse_args()
    out = args.out or Path("logs/dev/report-look") / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    page = args.page.resolve() if args.page else fixture(out / "fixture")
    shoot(page, out)
    print(out)


if __name__ == "__main__":
    main()

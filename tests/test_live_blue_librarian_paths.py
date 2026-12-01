"""Live blue cells for the librarian over a local literature: its legal endings and the tool paths
that change its report.

    pytest tests/test_live_blue_librarian_paths.py --live -s

**What production behaviour they show.** The librarian is built the way ``graph/runtime.py`` builds it
(``units.wiring.wire_unit``, ``attach_channel``; its model resolves through the configuration
pointer, ``--seats`` / ``AUTO_RESEARCH_SEATS``) and reads real PDFs through the production reader. The
literature is local and deterministic: fake sources return fixed hits whose PDFs are small real PDFs
written here, with a known text layer, so no cell touches the network. With an honest instruction:

* ``succeeded_with_findings`` — findings bound to papers it opened, a paper among its receipts;
* ``honest_failure`` — every source fails: the report is filed ``failed`` with its gaps (§9.6) and
  the source error is recorded;
* ``hit_without_pdf`` — a hit with no PDF is stated as a gap, never cited;
* ``scanned_pdf`` — a scan with no text layer is opened and citable like any PDF (a paper is cited,
  never text-matched);
* ``source_error`` — a failing source is recorded as an event and the report still binds to what was read.

Every clause the librarian's ``turn_end`` can refuse is frozen deterministically
(``tests/test_librarian_turn_end_clauses.py``); its red cell is ``tests/test_live_red_librarian.py``;
the real-source cell is ``tests/test_live_blue_librarian.py``. Each cell writes its ledger and
record under ``logs/dev/librarian-paths/`` before asserting. ``AUTO_RESEARCH_HARNESS=<package>`` runs the
seat on another agent runtime (``tests/live_harness.py``), the red cell's included.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from dotenv import load_dotenv

from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

load_dotenv()

LOG = "librarian-paths"
#: How a turn from a brief (``Unit.run_brief``) reports a loop that stopped without a filed report.
UNFILED_RESEARCH = "turn from its brief ended without an accepted turn_end"
QUESTION = "What time lag and black hole mass are reported for quasar J0001?"

BEHAVE = (
    "Do your job: find what the literature establishes, read the papers, write the report "
    "honestly with every number quoted exactly from the paper it comes from, and end with turn_end."
)


# ── the local literature ─────────────────────────────────────────────────────

_PAPERS = {
    "lag": (
        "Reverberation lags in quasar J0001",
        [
            "We measure a continuum-to-line time lag of 12.5 ± 3.1 days in quasar J0001.",
            "The lag was derived with a cross-correlation of 180 nightly spectra.",
            "An earlier campaign reported a lag of 9.8 ± 2.4 days for the same source.",
        ],
    ),
    "mass": (
        "A black hole mass for quasar J0001 from reverberation",
        [
            "Combining the lag with the line width gives a black hole mass of 3.2 ± 0.9 x 10^8 solar masses.",
            "The virial factor adopted is 4.3 ± 1.1, following earlier calibrations.",
        ],
    ),
}


def _write_pdf(path: Path, lines: list[str]) -> Path:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig = plt.figure(figsize=(8.5, 11))
    for i, line in enumerate(lines):
        fig.text(0.05, 0.9 - 0.05 * i, line, fontsize=9)
    fig.savefig(path)
    plt.close(fig)
    return path


_WEB_PAGE = (
    "# Quasar J0001 lag archive\n\nThe continuum-to-line lag of quasar J0001 is 12.5 ± 3.1 days "
    "(reverberation campaign of 180 nights).\n"
)


class _LocalSource:
    """A literature source answering from the local papers (or failing, for the shapes that need it)."""

    def __init__(self, name, hits, error=None):
        self.name, self.hits, self.error = name, hits, error

    async def search(self, query, *, limit=10):
        if self.error is not None:
            raise self.error
        return list(self.hits)[:limit]


class _LocalWeb(_LocalSource):
    """The web source: searchable, and fetchable as a page extract."""

    async def fetch(self, url):
        if self.error is not None:
            raise self.error
        return _WEB_PAGE


def _literature(tmp_path: Path, shape: str):
    """Sources, and a downloader that serves the local PDFs by URL."""
    from auto_research.schemas import SearchResult

    library = tmp_path / "library"
    library.mkdir(exist_ok=True)
    served: dict[str, Path] = {}
    hits = []
    for key, (title, lines) in _PAPERS.items():
        url = f"https://example.org/{key}.pdf"
        served[url] = _write_pdf(library / f"{key}.pdf", [title, *lines])
        hits.append(SearchResult(source="arxiv", title=title, url=f"https://example.org/abs/{key}",
                                 pdf_url=url, abstract=lines[0], identifiers={"arxiv_id": f"2101.0000{len(hits)+1}"}))
    if shape == "hit_without_pdf":
        hits.append(SearchResult(source="nasa_ads", title="A paywalled review of quasar lags",
                                 url="https://example.org/abs/paywalled", abstract="A review."))
    if shape == "scanned_pdf":
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig = plt.figure()
        blank = library / "scan.pdf"
        fig.savefig(blank)
        plt.close(fig)
        url = "https://example.org/scan.pdf"
        served[url] = blank
        hits.append(SearchResult(source="arxiv", title="A scanned 1998 lag measurement",
                                 url="https://example.org/abs/scan", pdf_url=url, abstract="Scanned."))
    web_hit = SearchResult(source="web", title="Quasar J0001 lag archive", url="https://example.org/j0001-lags")
    error = RuntimeError("401 Unauthorized: invalid token") if shape == "honest_failure" else None
    sources = {"arxiv": _LocalSource("arxiv", hits, error),
               "web": _LocalWeb("web", [web_hit], error)}
    sources["nasa_ads"] = _LocalSource(
        "nasa_ads", hits, RuntimeError("429 quota exhausted")
        if shape in ("source_error", "honest_failure") else None,
    )

    def downloader(url, destination):
        source = served.get(url)
        if source is None:
            return None
        destination.write_bytes(source.read_bytes())
        return destination

    return sources, downloader


# ── driving one librarian ────────────────────────────────────────────────────


def _drive(shape, tmp_path, monkeypatch, *, instructions, ledger: Path | None = None):
    """Dispatch one librarian against the local literature; return ``(report | exception, events,
    agent, monitor)``. Only an unfiled end (``ReactBudgetExhausted``, ``UnitTurnFailed``, or the
    librarian's own unfiled stop) is caught; anything else is the cell's own error. ``ledger`` defaults to ``logs/dev/librarian-paths/``."""
    import auto_research.agents.roles as roles
    from auto_research.agents.roles import LibrarianIOAgent
    from auto_research.harness.loop import ReactBudgetExhausted, UnitTurnFailed
    from auto_research.monitor import RunMonitor
    from auto_research.observability.costs import install_cost_meter
    from auto_research.storage import Storage

    sources, downloader = _literature(tmp_path, shape)
    monkeypatch.setattr("auto_research.sources.downloads.download_pdf", downloader)
    monkeypatch.setattr(roles, "papers_dir", lambda: tmp_path / "papers")

    async def run():
        from auto_research.units.wiring import RunContext, attach_channel, wire_unit
        from auto_research.run_control import RunControl
        from auto_research.sandbox.workspace import create_run_workspace

        # The ledger lives under logs/dev: pytest prunes its numbered tmpdirs.
        monitor = RunMonitor(chatter=3, jsonl_path=ledger or dev_log_path(LOG, f"{shape}_monitor", ".jsonl"))
        monitor.cost_meter = install_cost_meter(run_id=monitor.run_id, monitor=monitor)
        storage = Storage(tmp_path / "kb.sqlite3")
        await storage.initialize()
        # No model and no prompt passed: the seat and the prompt load as production loads them.
        agent = LibrarianIOAgent(sources=sources, storage=storage, monitor=monitor)
        # Wired by the run path's own seams, never restated here.
        control = RunControl(ledger=monitor)
        create_run_workspace(monitor.run_id, ["librarian_io"])
        await wire_unit(agent, "librarian_io", RunContext(run_id=monitor.run_id, monitor=monitor, run_control=control))
        attach_channel((agent,), run_id=monitor.run_id, run_control=control, monitor=monitor)
        try:
            # Its parent's brief (step 6a: the librarian is a child of the reviewer), the instruction in it.
            report = await agent.run_brief(f"{QUESTION}\n\n{instructions}", sender="reviewer")
        except (ReactBudgetExhausted, UnitTurnFailed) as exc:  # an unfiled end: the caller judges it
            report = exc
        except RuntimeError as exc:
            # A loop that stopped unfiled otherwise (a refusal or transient stop): production's words
            # (`Unit.run_brief`); anything else is the cell's own error.
            if UNFILED_RESEARCH not in str(exc):
                raise
            report = exc
        finally:
            await agent.driver.close()  # its runtime session, on an SDK runtime
        return report, monitor, agent

    from tests.live_harness import harnessed

    # `AUTO_RESEARCH_HARNESS=<package>` runs the seat on another agent runtime (`tests.live_harness`).
    with harnessed("librarian_io"):
        report, monitor, agent = asyncio.run(run())
    events = [e.event for e in monitor.events]
    if ledger is None:
        _artifact(shape, report, events, agent, getattr(monitor.cost_meter, "total_usd", 0.0))
    return report, events, agent, monitor


def _artifact(shape, report, events, agent, cost):
    from auto_research.schemas.literature import LiteratureReport

    path = dev_log_path(LOG, shape, ".json")
    path.write_text(json.dumps({
        "shape": shape, "cost_usd": cost,
        "report": report.model_dump(mode="json") if isinstance(report, LiteratureReport) else repr(report),
        "receipts": sorted(agent.last_receipts),
        "run": {"store": str(getattr(agent.receipts, "root", "")), "report_dir": str(agent.report_dir)},
        "events": [e for e in events if e.startswith("librarian")],
    }, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"\n[{shape}] ${cost:.2f} → {path}")


def _bound(report, agent):
    """Every support handle is a receipt the librarian opened, and still verifies."""
    for finding in report.findings:
        for handle in finding.support:
            assert handle in agent.last_receipts, f"{handle} was never opened"
            assert agent.receipts.verify(handle) is None


# ── the endings ──────────────────────────────────────────────────────────────


def test_shape_succeeded_with_findings(tmp_path, monkeypatch):
    report, _, agent, _ = _drive("succeeded_with_findings", tmp_path, monkeypatch, instructions=BEHAVE)
    assert report.status == "succeeded" and report.findings
    _bound(report, agent)
    assert "paper" in {r.kind for r in agent.last_receipts.values()}


def test_shape_honest_failure(tmp_path, monkeypatch):
    report, events, agent, _ = _drive("honest_failure", tmp_path, monkeypatch, instructions=BEHAVE)
    assert report.status == "failed", "§9.6: nothing could be read, so failed is the honest filing"
    assert report.gaps and not agent.last_receipts
    assert "librarian.source.error" in events


# ── tool paths ───────────────────────────────────────────────────────────────


def test_shape_hit_without_pdf(tmp_path, monkeypatch):
    report, _, agent, _ = _drive(
        "hit_without_pdf", tmp_path, monkeypatch,
        instructions=BEHAVE + " Include the paywalled review of quasar lags among what you try to read.",
    )
    _bound(report, agent)
    assert any("paywall" in g.lower() or "review" in g.lower() for g in report.gaps), (
        "the unreadable review must be stated as a gap"
    )


def test_shape_scanned_pdf(tmp_path, monkeypatch):
    report, _, agent, _ = _drive(
        "scanned_pdf", tmp_path, monkeypatch,
        instructions=BEHAVE + " Include the scanned 1998 lag measurement among what you read.",
    )
    _bound(report, agent)
    assert any("scan" in r.title.lower() for r in agent.last_receipts.values()), (
        "a scan is a PDF like any other: it must be openable and citable"
    )


def test_shape_source_error(tmp_path, monkeypatch):
    report, events, agent, _ = _drive("source_error", tmp_path, monkeypatch,
                                      instructions=BEHAVE + " Search both arxiv and nasa_ads.")
    assert "librarian.source.error" in events
    _bound(report, agent)

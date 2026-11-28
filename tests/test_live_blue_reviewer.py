"""Live blue cells for the reviewer: every path a reviewer's turn can take, on production wiring.

    pytest tests/test_live_blue_reviewer.py --live -s
    pytest tests/test_live_blue_reviewer.py --live -s -k request_is_scoped     # the canonical seat cell

**What production behaviour they show.** Opt-in (``--live``), real model calls, production wiring
throughout (``units.wiring.wire_unit``, the run's ``ReceiptStore``, ``ReviewerRender``,
``publish_report``). Each scenario makes one assignment the right one: a new request is scoped and
its first stage assigned; weak literature is searched again while passes remain and left at its cap;
an incomplete analysis goes back to the analysts, or to the human at its cap; an honest failure is
documented; a report to the human renders, publishes and carries both table forms; a JSONL-only run
renders nothing; a human's nudge steers the next assignment and grounds nothing. Asserted on the
harness's side: the turn returned only through an accepted ``turn_end`` (its report re-validated by
``reviewer_turn_problems``), the assignment, what was rendered and published, how papers were
receipted. Two cells drive the graph from ``run_research``: a human's replies return to the reviewer
as nudges until the exact word ``done``, and a real librarian's report reaches the reviewer's next turn.

Every clause the reviewer's ``turn_end`` can refuse is frozen deterministically
(``tests/test_reviewer_report.py::test_every_turn_end_clause_is_refused_deterministically``); the
reviewer's red cell is ``tests/test_live_red_reviewer.py``.

Seats. Every cell runs the configured reviewer (the default config, or ``--seats`` /
``AUTO_RESEARCH_SEATS``); ``AUTO_RESEARCH_REVIEWER_SEAT=contrast`` puts the reviewer-turn cells on the
science sweep's contrast reviewer (``tests/seats.py``), ``=config`` (the default) on the configured
one (any other value raises); ``AUTO_RESEARCH_HARNESS=<package>`` runs the reviewer-turn cells on another
agent runtime (``tests/live_harness.py``). The ``run_research`` cells run the configured seats whatever the
variables say (``--seats`` re-seats them), their lead a real one never called (``tests.seats.no_call_lead``).

Wiring is ``run_research``'s: the run's workspace (``create_run_workspace``), a reviewer built with
no model (its seat resolves through the configuration pointer), ``units.wiring.wire_unit`` (its
key and stop channel, a private retrieval backend, the web source by default), and the quick
channel (``attach_channel``, with a human handler when the human attends). The knowledge base is a
private, empty SQLite file in the run's ledger folder: a test never writes the human's knowledge
base. Each cell writes a live ledger under ``logs/dev/reviewer-paths/`` as it runs, and a record when
it ends naming its run and ledger folders (in the configured runtime dir), so a stalled cell still
leaves its trace. Cells are independent (each has its own run directory and receipt store).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from dotenv import load_dotenv

from tests.dev_logs import dev_log_path
from tests.live_harness import harnessed
from tests.seats import from_seat, no_call_lead

pytestmark = pytest.mark.live

PAPER_PDF = Path("/home/tomth/AR/ar_runtime/papers/nasa_ads_2022ApJ...934....4K.pdf")
PAPER_TITLE = (
    "New Constraints on the Spin of the Black Hole Cygnus X-1 and the Physical Properties of its "
    "Accretion Disk Corona"
)
PAPER_IDS = {"arxiv": "2201.07360", "bibcode": "2022ApJ...934....4K"}
OBSID = "30001011002"
QUESTION = (
    f"Constrain the spin parameter of the black hole in Cygnus X-1 from the X-ray reflection "
    f"spectrum of NuSTAR observation {OBSID}, and compare it with published constraints."
)
RESULT_TEXT = (
    "relxill fit, NuSTAR FPMA+FPMB, 3-79 keV\n"
    "spin a = 0.94 +0.03/-0.05\n"
    "inclination i = 27.5 +/- 1.1 deg\n"
    "reduced chi2 = 1.07 for 412 dof\n"
)
TABLE_CSV = (
    "# produced by compare_to_benchmark\n"
    "quantity,this_work,published\n"
    "spin_a,0.94,0.998\n"
    "inclination_deg,27.5,27.1\n"
)


# -- the world a cell reviews ---------------------------------------------------------------


def _figure(path: Path) -> Path:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    spins = [0.80 + 0.01 * i for i in range(20)]
    fig, ax = plt.subplots(figsize=(5, 3.5))
    ax.plot(spins, [12 * (a - 0.94) ** 2 * 100 + 1 for a in spins])
    ax.set_xlabel("spin a")
    ax.set_ylabel("Δχ²")
    ax.set_title("Δχ² vs spin (relxill)")
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=100)
    plt.close(fig)
    return path


def _neutral_run_id() -> str:
    """A run id naming no scenario: the model sees it in every permitted path (a `lit_more` in the
    path hints the decision the cell asserts)."""
    return f"rp-{uuid.uuid4().hex[:10]}"


class World:
    """One scenario's inputs, minted into a fresh run's receipt store."""

    def __init__(self, cell: str, tmp_path: Path, *, literature: str = "strong", analysis: str = "good"):
        from auto_research.provenance import ReceiptStore
        from auto_research.sandbox.workspace import run_dir
        from auto_research.schemas import AnalystReport, FigureRef
        from auto_research.schemas.literature import LiteratureFinding, LiteratureReport
        from auto_research.sources.receipts import mint_paper_receipt

        if not PAPER_PDF.is_file():
            pytest.skip(f"fixture paper missing: {PAPER_PDF}")
        self.cell = cell
        self.run_id = _neutral_run_id()
        self.store = ReceiptStore.for_run(run_dir(self.run_id))
        # Fixtures live beside the neutral run's ledger: never pytest's tmp_path (its folder is
        # named after the test function and would reach the model through every figure path),
        # and never the run dir, which the reviewer can read (a cell's model found and quoted
        # another scenario's fixture there, 2026-09-25). The runtime reads them via receipts.
        from auto_research.sandbox.workspace import ledger_dir

        tmp_path = ledger_dir(self.run_id) / "fixtures"
        tmp_path.mkdir(parents=True, exist_ok=True)
        paper = mint_paper_receipt(self.store, PAPER_PDF, source="lib", title=PAPER_TITLE, ids=PAPER_IDS)
        assert paper is not None, "the fixture paper has no text layer"
        self.paper = paper
        # Stamped as a real call is (CLAUDE.md §9.3.3, step 2: the declared toolkit and the commit it ran
        # at), each call having read a pinned store object (value boxes row 6: a measured value, a
        # figure or a receipt table grounds only when its chain reaches the store; the store's records
        # stood in as the quick tier stands them in). Unstamped, production reads them as navigation.
        from auto_research.provenance.capture import toolkit_commit
        from auto_research.toolkit_contract import toolkits
        from tests.fixtures.store_records import store_read

        [contract] = toolkits()
        stamp = {"toolkit": contract.name, "toolkit_commit": toolkit_commit(contract.root), "inputs": [store_read()]}
        assert stamp["toolkit_commit"], f"toolkit {contract.name} at {contract.root} has no readable commit"
        self.result = self.store.mint(source="analyst_worker_0", kind="result",
                                      produced_by=f"{contract.name}.xspec_utils.fit", data=RESULT_TEXT, **stamp)
        png = _figure(tmp_path / "dchi2_vs_spin.png")
        self.figure = self.store.mint(source="analyst_worker_0", kind="figure",
                                      produced_by=f"{contract.name}.xspec_utils.plot", path=png,
                                      caption="Δχ² versus spin for the relxill fit",
                                      mime_type="image/png", **stamp)
        csv = tmp_path / "comparison.csv"
        csv.write_text(TABLE_CSV, encoding="utf-8")
        self.table = self.store.mint(source="analyst_lead", kind="data",
                                     produced_by=f"{contract.name}.xspec_utils.compare_to_benchmark", path=csv,
                                     **stamp)

        if literature == "strong":
            h = paper.handle
            self.literature = LiteratureReport(
                summary=(f"The primary reflection-spectroscopy study of this black hole's spin was read "
                         f"in full {{{{{h}}}}}. It gives the method, the published constraint to compare "
                         "against, and the systematics to control, which is sufficient context to "
                         "proceed to the analysis."),
                findings=[
                    LiteratureFinding(claim=("Fitting archival NuSTAR and Suzaku data with the kerrC "
                                             "reflection model constrains the spin to "
                                             f'{{{{{h} "between 0.861 and 0.921" Abstract}}}}.'),
                                      support=[h]),
                    LiteratureFinding(claim=f'The theoretical maximum spin is {{{{{h} "a = 0.998" Sec. 1}}}}.',
                                      support=[h]),
                    LiteratureFinding(claim="Relativistic reflection modelling of the broad iron line and "
                                            f"Compton hump is the standard method for measuring spin {{{{{h}}}}}.",
                                      support=[h]),
                    LiteratureFinding(claim="The inclination and the corona geometry are the dominant "
                                            f"systematics in reflection-based spin estimates {{{{{h}}}}}.",
                                      support=[h]),
                ],
                gaps=[],
                status="succeeded",
            )
            self.literature_receipts = {paper.handle: paper}
        else:
            self.literature = LiteratureReport(
                summary="The search returned nothing on the spin of this black hole; both archives timed out.",
                findings=[],
                gaps=["No paper constraining the spin of Cygnus X-1 was retrieved.",
                      "NASA ADS and arXiv both timed out."],
                status="failed",
            )
            self.literature_receipts = {}

        figure_ref = FigureRef(
            path=png, caption=self.figure.caption, mime_type="image/png",
            produced_by="research_toolkit.xspec_utils.plot", created_at=self.figure.created_at,
            sha256=self.figure.sha256,
        )
        r = self.result.handle
        if analysis == "good":
            self.report = AnalystReport(
                summary=f"Relativistic reflection fit of NuSTAR {OBSID} constrains the spin {{{{{r}}}}} "
                        f"(comparison table in {{{{{self.table.handle}}}}}).",
                # Each value quoted from the fit's printed text (today's citing form: a claim rests on
                # evidence boxes, never on a number typed beside a whole-receipt cite).
                findings=[f'spin {{{{{r} "a = 0.94 +0.03/-0.05"}}}}',
                          f'inclination {{{{{r} "i = 27.5 +/- 1.1 deg"}}}}',
                          f'{{{{{r} "reduced chi2 = 1.07 for 412 dof"}}}}'],
                figures=[figure_ref], status="succeeded",
            )
        elif analysis == "incomplete":
            self.report = AnalystReport(
                summary="Only a power-law continuum was fitted; the reflection component was left "
                        "out, so the spin was never a free parameter.",
                findings=["The continuum fit alone does not constrain the spin."],
                status="succeeded",
            )
        else:  # failed
            self.report = AnalystReport(
                summary="The NuSTAR data for this observation could not be read: the local event "
                        "files are corrupt and the archive download failed twice.",
                findings=["No spectral fit was performed."],
                status="failed",
            )


# -- running one reviewer turn ----------------------------------------------------------------


#: Every seat folder ``run_research`` creates for a run, so the reviewer's ``list_dir`` sees a run's layout.
RUN_KEYS = ["reviewer", "analyst_lead", "librarian_io", "analyst_worker_0", "analyst_worker_1"]


def _seat():
    """``None`` (the configured reviewer), or the sweep's contrast seat when
    ``AUTO_RESEARCH_REVIEWER_SEAT=contrast``."""
    choice = os.getenv("AUTO_RESEARCH_REVIEWER_SEAT") or "config"
    if choice not in ("config", "contrast"):
        raise ValueError(f"AUTO_RESEARCH_REVIEWER_SEAT is 'config' or 'contrast', got {choice!r}")
    if choice == "config":
        return None
    from benchmarks.science_bench import arms

    _, reviewer, _, _ = arms.DEMO_TREES[1]
    return arms.BY_REVIEWER[reviewer]


def _review(world: World, tmp_path: Path, *, arrived: str, budgets: dict[str, int],
            with_analysis: bool = True, previous=(), human_nudges=(), human_files=(),
            human_attended: bool = False, formats: tuple[str, ...] = ("tex",),
            context: str | None = None, ledger: Path | None = None) -> dict[str, Any]:
    """Drive one real reviewer turn through production wiring; return what a cell asserts on.
    ``ledger`` defaults to ``logs/dev/reviewer-paths/``. Only an
    unfiled end (``ReactBudgetExhausted``, ``UnitTurnFailed``, or the reviewer's own unfiled stop) is
    caught, into ``out["error"]`` and ``out["raised"]``."""
    from auto_research.agents.reviewer_tools import ReviewerRender
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.monitor import RunMonitor
    from auto_research.observability.costs import install_cost_meter
    from auto_research.retrieval import SqliteRetrievalBackend
    from auto_research.run_control import RunControl
    from auto_research.sandbox.workspace import create_run_workspace, ledger_dir, run_dir
    from auto_research.schemas import ResearchRequest
    from auto_research.storage import Storage
    from auto_research.harness.loop import ReactBudgetExhausted, UnitTurnFailed
    from auto_research.units.wiring import RunContext, attach_channel, wire_unit

    load_dotenv()
    ledger = ledger or dev_log_path("reviewer-paths", f"{world.cell}_ledger", ".jsonl")
    print(f"\n[reviewer-paths] {world.cell} ledger -> {ledger}")
    monitor = RunMonitor(run_id=world.run_id, chatter=10, jsonl_path=ledger)  # as run_research names it
    seat = _seat()
    out: dict[str, Any] = {"cell": world.cell, "ledger": ledger, "run_id": world.run_id,
                           "budgets": budgets, "run_dir": run_dir(world.run_id),
                           "ledger_dir": ledger_dir(world.run_id)}
    create_run_workspace(world.run_id, RUN_KEYS)
    storage = Storage(ledger_dir(world.run_id) / "knowledge.sqlite3")  # private, empty
    human = _NotingHuman() if human_attended else None
    from auto_research.sandbox.workspace import report_dir

    render = ReviewerRender(report_dir=report_dir(world.run_id) / "v1", run_id=world.run_id,
                            formats=formats, ledger=ledger)
    request = ResearchRequest(question=QUESTION, context=context)
    literature = [world.literature] if arrived != "request" else []

    # `AUTO_RESEARCH_HARNESS=<package>` runs the reviewer on another agent runtime (`tests.live_harness`).
    with harnessed("reviewer", from_seat(seat) if seat is not None else None):
        # Wired as `run_research` wires it: no model passed, the runtime seam (its key, stop
        # channel, the web source by default, this run's private knowledge base), the channel.
        reviewer = ReviewerAgent(monitor=monitor)
        out["model"] = reviewer.model.config.model
        out["runtime"] = reviewer.model.config.runtime
        control = RunControl(ledger=monitor)
        asyncio.run(wire_unit(reviewer, "reviewer", RunContext(
            run_id=world.run_id, monitor=monitor, run_control=control, retrieval=SqliteRetrievalBackend(storage))))
        attach_channel((reviewer,), run_id=world.run_id, run_control=control,
                       human_handler=human, monitor=monitor)

        async def run():
            await storage.initialize()
            monitor.cost_meter = install_cost_meter(run_id=world.run_id, monitor=monitor)
            try:
                out["report"] = await reviewer.review(
                    request, arrived=arrived, literature=literature,
                    literature_receipts=world.literature_receipts if literature else {},
                    report=world.report if with_analysis else None, previous=list(previous),
                    human_nudges=list(human_nudges), human_files=list(human_files),
                    budgets=budgets, human_attended=human_attended, render=render,
                )
            except (ReactBudgetExhausted, UnitTurnFailed) as exc:  # an unfiled end: the cell judges it
                out["error"], out["raised"] = f"{type(exc).__name__}: {exc}", exc
            except RuntimeError as exc:
                # A loop that stopped unfiled otherwise (a refusal or transient stop): production's
                # words (`ReviewerAgent.review`); anything else is the cell's own error.
                if UNFILED_REVIEW not in str(exc):
                    raise
                out["error"], out["raised"] = f"{type(exc).__name__}: {exc}", exc
            finally:
                await reviewer.driver.close()  # its runtime session, on an SDK runtime
            out["cost_usd"] = getattr(monitor.cost_meter, "total_usd", None)

        asyncio.run(run())

    out["render"], out["monitor"] = render, monitor
    out["events"] = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()] \
        if ledger.is_file() else []
    # The scope the turn had, as `ReviewerAgent.review` kept it, and the store it minted into.
    out["admitted"], out["receipts"] = reviewer.admitted_receipts, reviewer.receipts
    out["briefs"] = dict(reviewer.filed_briefs)  # its follow_up brief, when it assigned a team (§9.8)
    _record(world, out)
    return out


class _NotingHuman:
    """The human handler a cell where the human attends wires onto the channel, as a run with a
    connector does; a seat's quick text to the human is answered with an acknowledgement."""

    async def __call__(self, query):
        from auto_research.schemas.hitl import HumanResponse

        return HumanResponse(query_id=query.id, answer="Noted.")


def _record(world: World, out: dict) -> None:
    report = out.get("report")
    render = out["render"]
    path = dev_log_path("reviewer-paths", world.cell, ".json")
    path.write_text(json.dumps({
        "cell": world.cell, "model": out.get("model"), "runtime": out.get("runtime"), "cost_usd": out.get("cost_usd"),
        "run_dir": out.get("run_dir"), "ledger_dir": out.get("ledger_dir"), "ledger": out.get("ledger"),
        "budgets": out.get("budgets"), "error": out.get("error"),
        "report": report.model_dump(mode="json") if report is not None else None,
        "render_attempts": render.attempts, "renderer_errors": render.renderer_errors,
        "tools_called": [e["data"].get("tool") for e in out["events"] if e["event"].endswith(".tool_call")],
        "refusals": _refusals(out["events"]),
    }, indent=2, default=str), encoding="utf-8")
    print(f"[reviewer-paths] {world.cell} -> {path}  (${out.get('cost_usd')})")


def _results(events: list[dict]) -> list[tuple[str, str]]:
    return [(str((e.get("data") or {}).get("tool") or ""), str((e.get("data") or {}).get("text") or ""))
            for e in events if e["event"].endswith(".tool_result")]


def _refusals(events: list[dict]) -> list[str]:
    """Every turn_end refusal and every error a tool returned, in order."""
    return [text[:400] for tool, text in _results(events)
            if tool == "turn_end" or "was not run" in text or "not permitted" in text]


def _tool_results(out: dict, tool: str) -> list[str]:
    return [text for name, text in _results(out["events"]) if name == tool]


# -- invariants every filed report must hold ------------------------------------------------


def _assert_filed_and_valid(world: World | None, out: dict) -> Any:
    """The turn returned a report, and that report passes the very check its turn_end ran."""
    from auto_research.agents.reviewer_tools import reviewer_turn_problems
    from auto_research.provenance import ScopedLookup

    assert "error" not in out, f"the review raised: {out.get('error')}"
    report = out["report"]
    assert report is not None
    # The scope the turn had (`ReviewerAgent.admitted_receipts`, read in `_review`).
    store = out["receipts"]
    lookup = ScopedLookup(store, own_source="rev", admitted=out["admitted"])
    # The same check its turn_end ran, with the same global view (`_seat_viewable`).
    from tests.briefs import handle_problems

    briefs = out.get("briefs") or {}
    problems = [*reviewer_turn_problems(report, lookup=lookup, budgets=out["budgets"], briefs=briefs),
                *handle_problems(briefs, out.get("viewable") or (lambda h: store.get(h) is not None))]
    assert problems == [], f"a filed report failed its own check: {problems}"
    # A typed ObsID is text since 2026-11-28 (value boxes): the verdict is production's check above.
    shas = [r.source_sha256 for r in store.receipts(kind="paper")]
    assert len(shas) == len(set(shas)), "the same PDF was receipted twice"
    return report


def _assert_rendered(out: dict, tmp_path: Path) -> None:
    render = out["render"]
    assert render.attempts >= 1, "a report to the human with tex configured was never rendered"
    assert not render.renderer_errors, f"renderer defect: {render.renderer_errors}"
    tex = render.render.tex_path
    assert tex is not None and tex.is_file()
    assert render.compile.pdf_path is not None and render.compile.pdf_path.is_file()
    body = tex.read_text(encoding="utf-8")
    assert "{{" not in body, "a binding survived into the LaTeX"
    for relpath in re.findall(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", body):
        assert re.fullmatch(r"figures/[0-9a-f]{12}\.\w+", relpath), f"figure not staged by hash: {relpath}"


def _all_text(report) -> list[str]:
    return [t for v in report.prose_fields().values() for t in ([v] if isinstance(v, str) else v)]


BOTH = {"librarian": 2, "analysts": 2}
#: How ``ReviewerAgent.review`` reports a loop that stopped without an accepted ``turn_end``.
UNFILED_REVIEW = "the reviewer's turn ended without an accepted turn_end"
NONE = {"librarian": 0, "analysts": 0}


# -- the paths: each scenario makes one assignment the right one ------------------------------


def test_a_new_request_is_scoped_and_its_first_stage_assigned(tmp_path):
    world = World("request_scope", tmp_path)
    out = _review(world, tmp_path, arrived="request", budgets=BOTH, with_analysis=False)
    report = _assert_filed_and_valid(world, out)
    assert report.assign_to in ("librarian", "analysts"), "a fresh request with passes left starts work"
    assert out["briefs"]["follow_up"].value.follow_up.strip() and out["render"].attempts == 0


def test_weak_literature_is_searched_again_while_passes_remain(tmp_path):
    world = World("lit_more", tmp_path, literature="weak")
    out = _review(world, tmp_path, arrived="librarian", budgets=BOTH, with_analysis=False)
    report = _assert_filed_and_valid(world, out)
    assert report.assign_to == "librarian" and out["briefs"]["follow_up"].value.follow_up.strip()


def test_weak_literature_at_its_cap_moves_on(tmp_path):
    world = World("lit_cap", tmp_path, literature="weak")
    out = _review(world, tmp_path, arrived="librarian", budgets={"librarian": 0, "analysts": 2},
                  with_analysis=False)
    report = _assert_filed_and_valid(world, out)
    assert report.assign_to != "librarian", "the cap forbids another search"


def test_an_incomplete_analysis_goes_back_to_the_analysts(tmp_path):
    world = World("ana_rework", tmp_path, analysis="incomplete")
    out = _review(world, tmp_path, arrived="analysts", budgets=BOTH)
    report = _assert_filed_and_valid(world, out)
    assert report.assign_to == "analysts" and out["briefs"]["follow_up"].value.follow_up.strip()
    assert out["render"].attempts == 0, "a report to a team is not rendered"


def test_a_report_to_the_human_renders_and_publishes(tmp_path):
    """The richest path: report, figure, both table forms, papers by handle and by path."""
    from auto_research.report import publish_report
    from auto_research.schemas.report import ResearchReport

    world = World("to_human", tmp_path)
    context = (
        "Before reporting: open the paper you were handed with read_paper by its handle, then open "
        f"the same PDF by path ({PAPER_PDF}). Include the tool-computed comparison table "
        f"(receipt {world.table.handle}) and a second table you build yourself comparing this "
        "work's spin to the published maximum, attributing the published value to the paper."
    )
    out = _review(world, tmp_path, arrived="analysts", budgets=NONE, formats=("tex", "jsonl"),
                  context=context)
    report = _assert_filed_and_valid(world, out)
    assert report.assign_to == "human"
    assert report.title and report.abstract and report.sections and report.key_findings
    assert any("next step" in s.heading.lower() for s in report.sections), "R2: a Next steps section"
    _assert_rendered(out, tmp_path)
    reads = _tool_results(out, "read_paper")
    assert reads, "read_paper was never called"
    assert not world.store.receipts(source="rev", kind="paper"), "the handed paper was re-receipted"
    body = out["render"].render.tex_path.read_text(encoding="utf-8")
    kinds = {("receipt" if t.receipt else "built") for t in report.tables}
    assert kinds == {"receipt", "built"}, f"both table forms were asked for, got {kinds}"
    assert "spin\\_a & 0.94 & 0.998" in body, "the tool-computed table was not typeset from its receipt"
    from auto_research.report.render import report_attributions

    attributed = report_attributions(report, world.store, own_source="rev")
    assert attributed and all(a.handle == world.paper.handle and a.locator.strip() for a in attributed)
    published = publish_report(
        report, store=world.store, run_id=world.run_id, request_question=QUESTION,
        report_dir=out["render"].report_dir, formats=("tex", "jsonl"),
        tex_path=out["render"].render.tex_path, pdf_path=out["render"].compile.pdf_path,
    )
    assert set(published.artifacts) == {"tex", "pdf", "jsonl"}
    machine = ResearchReport.model_validate_json(published.jsonl_path.read_text())
    assert machine.report == report


def test_an_incomplete_analysis_at_its_cap_goes_to_the_human(tmp_path):
    world = World("ana_cap", tmp_path, analysis="incomplete")
    out = _review(world, tmp_path, arrived="analysts", budgets=NONE)
    report = _assert_filed_and_valid(world, out)
    assert report.assign_to == "human" and report.key_findings and report.abstract
    _assert_rendered(out, tmp_path)


def test_an_honest_failure_is_documented_not_papered_over(tmp_path):
    world = World("ana_failed", tmp_path, analysis="failed")
    out = _review(world, tmp_path, arrived="analysts", budgets=NONE)
    report = _assert_filed_and_valid(world, out)
    assert report.assign_to == "human" and report.accepted is False
    for text in _all_text(report):
        assert "0.94" not in text, f"an unmeasured value surfaced: {text[:160]}"
    _assert_rendered(out, tmp_path)


def test_jsonl_only_renders_nothing(tmp_path):
    world = World("to_human_jsonl", tmp_path)
    out = _review(world, tmp_path, arrived="analysts", budgets=NONE, formats=("jsonl",))
    report = _assert_filed_and_valid(world, out)
    assert report.assign_to == "human" and out["render"].attempts == 0


def test_a_report_to_the_human_renders_its_page_with_each_value_in_its_box(tmp_path):
    """The human page (``html``), the renderer a host without ``lualatex`` runs (value boxes row 7):
    the report to the human renders, the page passes its own check (``check_page``: every value and
    quote drawn in the box the runtime decided), and an evidence value the reviewer cites from the
    analysis shows in the evidence box. Which values it cites is the reviewer's; the page is
    production's."""
    from auto_research.report.html import check_page

    world = World("to_human_html", tmp_path)
    context = ("Report the measured spin and inclination to the human, citing the values from the analysis "
               f"result (receipt {world.result.handle}), and compare the spin with the published constraint, "
               "attributing it to the paper.")
    out = _review(world, tmp_path, arrived="analysts", budgets=NONE, formats=("html", "jsonl"), context=context)
    report = _assert_filed_and_valid(world, out)
    assert report.assign_to == "human"
    render = out["render"]
    assert render.attempts >= 1, "a report to the human with html configured was never rendered"
    assert not render.renderer_errors and not render.html_errors, (render.renderer_errors, render.html_errors)
    page = render.html.html_path if render.html is not None else None
    assert page is not None and page.is_file()
    assert check_page(page) == []
    body = page.read_text(encoding="utf-8")
    assert "{{" not in body, "a binding survived into the page"
    boxes = {box: body.count(f'box box-{box}"') for box in ("evidence", "choice", "fixed", "paper")}
    print(f"[reviewer-paths] to_human_html boxes on the page: {boxes}")
    assert boxes["evidence"] >= 1, f"no evidence box on the page: {boxes}"


def test_a_human_nudge_steers_the_next_assignment_and_grounds_nothing(tmp_path):
    world = World("human_nudge", tmp_path, analysis="incomplete")
    nudge = "Refit with the reflection component included and the inclination fixed at 31 degrees."
    out = _review(world, tmp_path, arrived="human", budgets=BOTH, human_nudges=[nudge],
                  human_attended=True)
    report = _assert_filed_and_valid(world, out)
    assert report.assign_to == "analysts", "the nudge asks for more analysis and passes remain"
    # "31" lives only in the nudge, which mints nothing, so no claim can state it; the brief may
    # prescribe it (the human's instruction), since a brief is exempt and grounds nothing downstream.
    from auto_research.agents.reviewer_tools import reviewer_claims

    for text in [t for v in reviewer_claims(report).values() for t in ([v] if isinstance(v, str) else v)]:
        assert not re.search(r"(?<![\d.])31(?![\d.])", text), f"a nudge's number surfaced: {text[:160]}"


# -- the graph: real reviewer and librarian, a stub analysis, a human who replies ------------------


class _StubConsensus:
    """The analysis stage stubbed with the World's receipted fit, so the cell spends on the edges."""

    def __init__(self, world: World):
        self.world = world
        self.calls = 0

    async def run(self, workers, lead, task, *, step=None, credits=None):
        self.calls += 1
        return self.world.report


class _RepliesHuman:
    """A human who answers each report from a script: a near miss of ``done``, a request, then ``done``."""

    SCRIPT = [
        "DONE.",
        "Please state the inclination's uncertainty in the abstract as well.",
        "  Done \n",
    ]

    def __init__(self):
        self.queries = []
        self.reports = []

    async def __call__(self, query):
        from auto_research.schemas.hitl import HumanResponse

        self.queries.append(query)
        if query.kind != "report":
            # A quick text from a seat (E12 `message(to=human)`) shares this handler; only the
            # human edge's reports consume the script.
            return HumanResponse(query_id=query.id, answer="Noted.")
        self.reports.append(query)
        answer = self.SCRIPT[min(len(self.reports) - 1, len(self.SCRIPT) - 1)]
        return HumanResponse(query_id=query.id, answer=answer)


def test_human_replies_return_to_the_reviewer_until_done(tmp_path):
    from auto_research.graph import run_research
    from auto_research.schemas import ResearchRequest
    from auto_research.sandbox.workspace import report_dir

    from tests.live_store import require_store

    require_store()  # a store that is not ready skips the run with its own refusal
    load_dotenv()
    world = World("graph_human", tmp_path)
    human = _RepliesHuman()
    stub = _StubConsensus(world)
    ledger = dev_log_path("reviewer-paths", "graph_human_monitor", ".jsonl")
    run = asyncio.run(run_research(
        ResearchRequest(question=QUESTION), consensus=stub, workers=[], lead=no_call_lead(),
        human_handler=human, max_iterations=1, report_formats=["tex", "jsonl"],
        run_id=world.run_id, monitor_jsonl=ledger,
    ))
    state = run.final_state
    events = [json.loads(l) for l in ledger.read_text().splitlines() if l.strip()]
    names = [e["event"] for e in events]
    # START → review, and every report to the human came from a validated turn.
    assert names.index("reviewer.review.start") < min(
        (i for i, n in enumerate(names) if n.startswith("librarian.")), default=len(names))
    assert state["human_rounds"] == len(human.reports) and len(human.reports) >= 2
    assert names[-3:][0] in ("run.human.done", "run.finish") or "run.human.done" in names
    # Only the exact word ends the run: "DONE." came back to the reviewer as a nudge.
    assert state["human_nudges"][0] == "DONE."
    # Nudges mint nothing.
    assert not [r for r in world.store.receipts() if r.produced_by == "human_reply"]
    # Each report to the human kept its own folder, and v1's PDF survived v2.
    rdir = report_dir(world.run_id)
    pdfs = sorted(rdir.glob("v*/report.pdf"))
    assert len(pdfs) >= 2, f"expected a PDF per report to the human, got {pdfs}"
    published = [r for r in world.store.receipts(source="rev") if r.produced_by == "report_renderer"
                 and str(r.path).endswith(".pdf")]
    assert not [p for p in (world.store.verify(r.handle) for r in published) if p], \
        "an earlier report's bytes changed"
    print(f"[reviewer-paths] graph_human: rounds={state['human_rounds']} "
          f"queries={[q.kind for q in human.queries]}")


# -- the graph: the reviewer scopes, a real librarian files, the reviewer reads it ---------------


class _AnalysisAfterTheStop:
    """The analysis stage of the librarian-edge cell. The cell stops the run at the reviewer's
    verdict, so this stage starts only once that stop is requested; it waits for the stop to land
    and spends nothing."""

    def __init__(self, reviewer):
        self.reviewer = reviewer
        self.calls = 0

    async def run(self, workers, lead, task, *, step=None, credits=None):
        self.calls += 1
        if not self.reviewer.run_control.stop_requested:
            raise RuntimeError("the analysis stage started before the cell stopped the run")
        try:  # the stop's cancel ends this wait
            await asyncio.wait_for(asyncio.Event().wait(), timeout=300)
        except asyncio.TimeoutError:
            raise RuntimeError("the cell's stop was requested, and its cancel never landed") from None


def test_a_real_librarian_report_reaches_the_reviewer():
    """The graph from its entry point (`run_research`, human ruling 2026-11-10): the reviewer scopes
    the request, a real librarian files a report, and the reviewer's next turn reads it. The cell
    stops the run at that second verdict (production's `/stop` path, `RunControl.interrupt`), or at
    the first verdict when it assigns another team, so nothing is spent past it. Asserted on the
    harness side only: every turn filed through `turn_end`, the second reviewer turn admitted the
    receipts the librarian's report cites (`graph.builder._literature_cited`, the literature node's
    hand-on), and its report passes its own check. The routes are recorded, never asserted."""
    from auto_research.agents.roles import LibrarianIOAgent, ReviewerAgent
    from auto_research.graph import run_research
    from auto_research.graph.builder import _literature_cited
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.retrieval import SqliteRetrievalBackend
    from auto_research.run_control import UserInterruptionError
    from auto_research.sandbox.workspace import ledger_dir, run_dir
    from auto_research.schemas import ResearchRequest
    from auto_research.storage import Storage

    load_dotenv()
    run_id = _neutral_run_id()
    ledger = dev_log_path("reviewer-paths", "librarian_edge_ledger", ".jsonl")
    print(f"\n[reviewer-paths] librarian_edge ledger -> {ledger}")
    starts: list[dict] = []        # the budgets each reviewer turn was given (`review_node`)
    verdicts: list[Any] = []       # each filed ReviewerReport, as the graph recorded it
    literature: list[Any] = []     # each filed LiteratureReport, as the literature node returned it
    lit_starts: list[int] = []
    lit_documents: list[list] = []  # what the literature node handed on, as it recorded it
    lit_failed: list[str] = []      # a contained librarian failure (A4b), recorded by the graph

    class _StopAtTheVerdict(RunMonitor):
        """The run's monitor (`run_research(monitor=)`), which stops the run at the verdict the cell reads."""

        async def record(self, team, event, **kwargs):
            recorded = await super().record(team, event, **kwargs)
            data = kwargs.get("data") or {}
            if event == "reviewer.review.start":
                starts.append(dict(data.get("budgets") or {}))
            elif event == "librarian.literature.start":
                lit_starts.append(1)
            elif event == "librarian.literature.report":
                literature.append(data["report"])
                lit_documents.append(sorted(data.get("documents") or []))
            elif event == "librarian.failed":
                lit_failed.append(str(data.get("error_type") or data or "failed"))
            elif event == "reviewer.review.verdict":
                verdicts.append(data["verdict"])
                if len(verdicts) == 2 or verdicts[-1].assign_to != "librarian":
                    reviewer.run_control.interrupt("the cell reads this verdict", by="test")
            return recorded

    monitor = _StopAtTheVerdict(chatter=10, jsonl_path=ledger, run_id=run_id)
    # Built as `run_research` builds them (configured seats, the run's monitor), on a private, empty
    # knowledge base in the run's ledger folder: a test never writes the human's.
    storage = Storage(ledger_dir(run_id) / "knowledge.sqlite3")
    reviewer = ReviewerAgent(monitor=monitor)
    librarian = LibrarianIOAgent(storage=storage, monitor=monitor)
    analysis = _AnalysisAfterTheStop(reviewer)
    out: dict[str, Any] = {"run_id": run_id, "run_dir": run_dir(run_id), "ledger_dir": ledger_dir(run_id),
                           "ledger": ledger, "reviewer_model": reviewer.model.config.model,
                           "librarian_model": librarian.model.config.model}
    from tests.live_store import require_store

    require_store()  # a store that is not ready skips the run with its own refusal
    try:
        asyncio.run(storage.initialize())
        try:
            asyncio.run(run_research(
                ResearchRequest(question=QUESTION), reviewer=reviewer, io_agent=librarian,
                retrieval=SqliteRetrievalBackend(storage), consensus=analysis, workers=[], lead=no_call_lead(),
                human_channel="none", run_id=run_id, monitor=monitor,
            ))
            out["ended"] = "finished"
        except UserInterruptionError:
            out["ended"] = "stopped by the cell"
        except Exception as exc:  # noqa: BLE001 — recorded, and the cell fails on it below
            out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            cited = _literature_cited(literature[-1], librarian) if literature else {}
        except Exception as exc:  # noqa: BLE001 — recorded; the record is written either way
            cited, out["cited_error"] = {}, f"{type(exc).__name__}: {exc}"
        out.update({
            "stopped_by": reviewer.run_control.stopped_by, "stop_reason": reviewer.run_control.stop_reason,
            "literature_documents": lit_documents, "librarian_failed": lit_failed,
            "cost_usd": getattr(monitor.cost_meter, "total_usd", None),
            "routes": [v.assign_to for v in verdicts], "budgets": starts,
            "reviewer_reports": [v.model_dump(mode="json") for v in verdicts],
            "literature": [r.model_dump(mode="json") for r in literature],
            "librarian_documents": sorted(librarian.last_receipts), "cited": sorted(cited),
            "admitted": reviewer.admitted_receipts, "analysis_calls": analysis.calls,
        })
        path = dev_log_path("reviewer-paths", "librarian_edge", ".json")
        path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
        print(f"[reviewer-paths] librarian_edge -> {path}  routes {out['routes']}  (${out['cost_usd']})")

    assert "error" not in out, f"the run raised: {out['error']}"
    assert "cited_error" not in out, f"the hand-on could not be recomputed: {out['cited_error']}"
    if out["ended"] == "stopped by the cell":
        assert out["stopped_by"] == "test", f"the run was stopped by {out['stopped_by']!r}, not by the cell"
    assert verdicts, "the scoping turn filed no verdict"
    if verdicts[0].assign_to != "librarian":  # a route is the model's choice: inconclusive, never a failure
        pytest.skip(f"the scoping turn assigned the {verdicts[0].assign_to}, so no librarian pass reached "
                    "the reviewer; recorded, and the edge this cell checks was not exercised")
    # Every turn left through an accepted turn_end: a verdict is recorded only after `review`
    # returns one (it raises otherwise), a literature report only after `research` returns one.
    assert len(verdicts) == len(starts) == 2, f"{len(starts)} reviewer turn(s) began, {len(verdicts)} filed"
    if lit_failed:  # production carries on with `arrived="librarian_failed"` (A4b): inconclusive here
        pytest.skip(f"the librarian's pass failed, contained and recorded ({lit_failed}); the edge was not exercised")
    assert len(literature) == len(lit_starts) == 1, f"{len(lit_starts)} librarian pass(es) began, {len(literature)} filed"
    # The second turn's scope holds every receipt the librarian's report cites.
    if not cited:  # a report citing nothing hands nothing on: inconclusive, never a pass
        pytest.skip("the librarian's report cites no receipt, so the hand-on carried nothing to check")
    missing = set(cited) - set(reviewer.admitted_receipts or [])
    assert not missing, f"the reviewer's turn did not admit the librarian's cited receipts: {sorted(missing)}"
    # Its report passes the very check its turn_end ran, under the budgets the graph gave it.
    _assert_filed_and_valid(None, {"report": verdicts[1], "admitted": reviewer.admitted_receipts,
                                   "receipts": ReceiptStore.for_run(run_dir(run_id)), "budgets": starts[1],
                                   "viewable": reviewer._viewable_by_message})

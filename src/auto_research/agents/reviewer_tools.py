"""The reviewer's report surface and the check its ``turn_end`` runs.

The reviewer files one :class:`~auto_research.schemas.review.ReviewerReport` per review through the
shared ``write_report`` / ``edit_report`` / ``turn_end`` tools, like every other unit. What is the
reviewer's own lives here: which fields its ``edit_report`` declares, what each decision requires
before the turn may end, and the render-and-compile step that makes the ``.tex`` part of the check
rather than a step after it (CLAUDE.md §2b: a role's artifact is validated at its edge).

What ``turn_end`` refuses, and why each is here:

* **No report.** Nothing is composed on the reviewer's behalf.
* **No assignee.** The graph routes on ``assign_to``; a report that names no team goes nowhere.
* **A task with nothing to hand on.** A report to the librarian or the analysts hands that team the
  turn's ``follow_up`` brief verbatim (a report of its own on that edge, CLAUDE.md §9.8, checked by
  ``turn_brief_problems``), so an assignment without one is not a decision.
* **An assignment with no passes left**, naming the cap, which is Python's.
* **A report to the human missing its parts** (title, abstract, a section, a finding).
* **A number no evidence grounds**, anywhere in the report (the brief, ``follow_up``, is a
  prescription, not a claim, human 2026-09-25, and no field of the report). Evidence is what the analysis produced — toolkit
  results, commits, papers by attribution — never what a role read (``is_evidence``). Any receipt the reviewer can read grounds
  any field, except an input (the request, a dispatched task, a file the human sent), which grounds
  a text only when that text cites it (:func:`reviewer_scope`). The human's reply text is a nudge,
  never a receipt, so it grounds nothing.
* **A citation of anything that is not evidence** — a file read, a search, a web page, the shell,
  a brief, a file the human sent, an earlier published report — named by what it is.
* **A report the renderer cannot place** (an unparseable table receipt, a figure handle that is not
  a figure) and a character the font cannot typeset. Any other compile failure is the renderer's
  bug: it is recorded on :class:`ReviewerRender` for the graph to report loudly, and it does not
  hold the model in a loop it cannot leave.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from dataclasses import dataclass, field
from pathlib import Path

from auto_research.provenance import ReceiptLookup, check_report_fields
from auto_research.report.html import HtmlResult, render_html
from auto_research.report.render import CompileResult, RenderResult, compile_report, render_report
from auto_research.schemas.review import ReviewerReport

#: The reviewer's receipt source key: its own opened papers and its rendered reports are ``rev:``.
REVIEWER_SOURCE = "rev"

#: The fields the reviewer's report document holds, every one a real ``ReviewerReport`` field with a
#: block in ``report_edit.REVIEWER_BLOCKS`` (whose hints the tool descriptions list).
REVIEWER_REPORT_FIELDS: tuple[str, ...] = (
    "accepted", "rationale", "assign_to",
    "title", "abstract", "sections", "key_findings", "figures", "tables",
)
#: The reviewer files no ``status``: its decision is the verdict fields themselves.
REVIEWER_STATUS_VALUES: tuple[str, ...] = ()

#: What each team's pass is called when its cap is named in a refusal.
_PASS_NAMES = {"librarian": "research passes", "analysts": "analysis passes"}


def reviewer_scope(lookup: ReceiptLookup) -> list[str]:
    """The receipts that ground the reviewer's numbers without being cited in the same text.

    Everything the reviewer can read, except its inputs (the request, a dispatched task), whose
    words a text quotes as ``{{input:hN "…"}}``. Since 2026-11-03 a number is grounded by its own
    citation only, so this scope suggests the citation a typed number needs; it grounds nothing.
    """
    handles = getattr(lookup, "handles", None)
    return [h for h in (handles() if callable(handles) else []) if not h.startswith("input:")]


def _own_source(lookup: Any) -> str:
    """The source ``self:`` stands for in a reviewer's report: its lookup's own (a spawned reviewer's
    is its instance's, step 5), else the starting reviewer's (:data:`REVIEWER_SOURCE`)."""
    return getattr(lookup, "own_source", None) or REVIEWER_SOURCE


def reviewer_claims(report: ReviewerReport) -> dict[str, str | list[str]]:
    """The report's prose the grounding check reads: every field (its brief to the next team is a
    report of its own, ``follow_up``, which grounds nothing: human ruling 2026-09-25)."""
    return report.prose_fields()


@dataclass
class ReviewerRender:
    """Renders a finalizing report inside ``turn_end`` and keeps what the graph needs afterwards.

    ``formats`` is the run's ``report_formats``: each of ``tex`` (LaTeX + PDF) and ``html`` (the page
    with provenance popovers) runs its own path only when listed, and one format's fault never
    stops another's. ``render``, ``compile`` and ``html`` hold the last attempt, so after the loop
    the graph reads the files and any renderer error from here rather than rendering again.
    ``ledger`` is the run's ``monitor.jsonl``, from which the page rebuilds each call's arguments.
    """

    report_dir: Path
    run_id: str
    formats: Sequence[str] = ("tex",)
    ledger: Path | None = None
    render: RenderResult | None = None
    compile: CompileResult | None = None
    html: HtmlResult | None = None
    attempts: int = 0

    def __call__(
        self, report: ReviewerReport, lookup: ReceiptLookup, scope: Sequence[str] = (),
        numbers: Mapping[str, list] | None = None,
    ) -> list[str]:
        """``numbers``: the validator's own per-number answer (``check_report_fields(...,
        sources=True).numbers``), computed here over ``scope`` when not given."""
        if not {"tex", "html"} & set(self.formats):
            return []
        self.attempts += 1
        problems: list[str] = []
        if "tex" in self.formats:
            self.compile = None
            try:
                self.render = render_report(report, lookup, self.report_dir, run_id=self.run_id,
                                            own_source=_own_source(lookup))
                if self.render.problems:
                    problems.extend(self.render.problems)
                else:
                    self.compile = compile_report(self.report_dir)
                    problems.extend(self.compile.glyph_problems)
            except Exception as exc:  # noqa: BLE001 — a renderer fault is recorded, never the model's
                self.render = None
                self.compile = CompileResult(pdf_path=None, errors=[f"the LaTeX renderer raised {type(exc).__name__}: {exc}"])
        if "html" in self.formats:
            try:
                if numbers is None:
                    numbers = check_report_fields(
                        reviewer_claims(report), lookup, own_source=_own_source(lookup), itemised=(),
                        scope=scope, sources=True,
                    ).numbers
                # Written only when no format has a problem this attempt: a page is never left for
                # a report the turn has not accepted.
                self.html = render_html(report, lookup, self.report_dir, run_id=self.run_id,
                                        numbers=numbers, ledger=self.ledger, own_source=_own_source(lookup),
                                        write=not problems)
                problems.extend(self.html.problems)
            except Exception as exc:  # noqa: BLE001 — a renderer fault is recorded, never the model's
                self.html = HtmlResult(html_path=None, errors=[f"the HTML renderer raised {type(exc).__name__}: {exc}"])
        return list(dict.fromkeys(problems))

    @property
    def renderer_errors(self) -> list[str]:
        """Every renderer fault of the last attempt (never the model's to fix)."""
        return [*(self.compile.errors if self.compile is not None else []), *self.html_errors]

    @property
    def html_errors(self) -> list[str]:
        return list(self.html.errors) if self.html is not None else []


def reviewer_rules(turn: Any, report: ReviewerReport) -> list[str]:
    """Job ``route`` of the reviewer's report: a rationale; an assignee; an assignment to a team
    carries its ``follow_up`` brief and has a pass left (``turn.budgets``: passes remaining per team
    the graph caps); a report to the human has every part."""
    briefs = getattr(turn.report, "briefs", None) or {}
    budgets = dict(turn.budgets or {})
    problems: list[str] = []
    if not report.rationale.strip():
        problems.append("rationale is empty. State the evidence the decision rests on.")
    if report.assign_to is None:
        problems.append(
            "assign_to is empty. Set it to 'librarian' (your follow_up brief is the research "
            "questions), 'analysts' (your follow_up brief is the analysis task) or 'human' (the "
            "report is sent to the human to discuss)."
        )
    elif report.assign_to != "human":
        team = report.assign_to
        if "follow_up" not in briefs:
            problems.append(
                f"No follow_up brief is written. It is handed to the {team} verbatim as their task: "
                "write it with write_report and report set to follow_up, stating the questions to "
                "answer or the steps to run."
            )
        if budgets.get(team, 0) <= 0:
            problems.append(
                f"No {_PASS_NAMES[team]} remain in this run, so the {team} cannot be assigned. "
                "Assign another team, or send the report to the human with the open question "
                "stated as a limitation."
            )
    else:
        for name, present in (
            ("title", report.title.strip()),
            ("abstract", report.abstract.strip()),
            ("sections", report.sections),
            ("key_findings", report.key_findings),
        ):
            if not present:
                problems.append(
                    f"This report goes to the human, and {name} is empty. Write it — for an "
                    "incomplete analysis, say what was attempted and what blocked it."
                )
    return problems


def reviewer_render(turn: Any, report: ReviewerReport) -> list[str]:
    """Job ``render`` of the reviewer's report: a report to the human is rendered and compiled (its
    run's formats, ``ReviewerRender``), once every other job of the turn is clean."""
    from auto_research.agents.react import report_citations

    render = turn.render
    if report.assign_to != "human" or render is None:
        return []
    # The page's numbers from the turn's own citation pass (memoised, run with sources for a page).
    numbers = report_citations(turn, report).numbers if "html" in render.formats else None
    return render(report, turn.lookup, reviewer_scope(turn.lookup), numbers)


def reviewer_turn_problems(
    report: ReviewerReport | None,
    *,
    lookup: ReceiptLookup,
    scope: Sequence[str],
    budgets: Mapping[str, int],
    render: ReviewerRender | None = None,
    briefs: Mapping[str, Any] | None = None,
) -> list[str]:
    """The reviewer's result report as its ``turn_end`` judges it (its class's jobs), texts.

    ``scope`` is every handle the reviewer can read (``ScopedLookup.handles()``); ``budgets`` is
    how many passes remain for each team the graph caps (``librarian``, ``analysts``). ``render``
    runs only for a report to the human, and only once every other problem is fixed. ``briefs`` are
    the turn's briefs by id: an assignment to a team needs its ``follow_up`` brief (whose own jobs
    check its handles).
    """
    from types import SimpleNamespace

    from auto_research.agents.report_jobs import class_jobs
    from auto_research.guard.jobs import RESULT, UnitTurn, run

    holder = SimpleNamespace(
        written_report=report, briefs=dict(briefs or {}),
        provenance_check=lambda r, sources=False: check_report_fields(
            reviewer_claims(r), lookup, own_source=_own_source(lookup), itemised=(), scope=scope,
            sources=sources),
    )
    turn = UnitTurn(report=holder, lookup=lookup, budgets=budgets, render=render)
    return [p.text for p in run([(RESULT, report, class_jobs("reviewer_report"))], "turn_end", turn)]


# -- the reviewer's own tools -----------------------------------------------------------------

#: The reviewer reads papers through the shared reader (``agents/paper_tools.PaperReader``), the
#: librarian's path: the PDF itself attached, quotes checked against its text layer.
READ_PAPER_TOOL = "read_paper"

#: The description the reviewer's ``edit_report`` carries; its field prose comes from the model.
REVIEWER_EDIT_DESCRIPTION = (
    "Write plain text: the harness typesets the final report from it. Write a value a tool "
    "returned as its reference, {{handle#/key}}, which the runtime fills in; quote a value a tool "
    'printed as text, {{handle "exact text"}}; cite a whole result as {{handle}}; attribute a '
    'paper\'s value with its place, {{lib:p4 "value" Table 2}}. Place figures by their receipt handle, one "- handle" '
    "line under # figures."
)


"""The reviewer's report surface and the check its ``turn_end`` runs.

The reviewer files one :class:`~auto_research.schemas.review.ReviewerReport` per review through the
shared ``write_report`` / ``edit_report`` / ``turn_end`` tools, like every other unit. What is the
reviewer's own lives here: which fields its ``edit_report`` declares, what each decision requires
before the turn may end, and the render-and-compile step that makes the ``.tex`` part of the check
rather than a step after it (CLAUDE.md §2b: a role's artifact is validated at its edge).

What ``turn_end`` refuses, and why each is here:

* **No report.** Nothing is composed on the reviewer's behalf.
* **A report missing its parts** (title, abstract, a section, a finding): the report its parent
  receives (the human, at the root) is the final report.
* **A citation that does not stand**, anywhere in the report: every citation resolves,
  lies in the reviewer's citable scope, quotes exactly and, in the evidence box, reaches the store
  (the lineage job). A number typed outside a citation is text (value boxes, 2026-11-28). The
  human's reply text is a nudge, never a receipt, so it grounds nothing.
* **A citation of anything that is not evidence** — a file read, a search, a web page, the shell,
  a brief, a file the human sent, an earlier published report — named by what it is.
* **A report the renderer cannot place** (an unparseable table receipt, a figure handle that is not
  a figure) and a character the font cannot typeset. Any other compile failure is the renderer's
  bug: it is recorded on :class:`ReviewerRender` for the graph to report loudly, and it does not
  hold the model in a loop it cannot leave.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any
from dataclasses import dataclass, field
from pathlib import Path

from auto_research.provenance import ReceiptLookup, check_report_fields
from auto_research.report.html import HtmlResult, render_html
from auto_research.report.render import CompileResult, RenderResult, compile_report, render_report
from auto_research.schemas.report import Retirement
from auto_research.schemas.review import ReviewerReport

#: The reviewer's receipt source key: its own opened papers and its rendered reports are ``rev:``.
REVIEWER_SOURCE = "rev"

#: The fields the reviewer's report document holds, every one a real ``ReviewerReport`` field with a
#: block in ``report_edit.REVIEWER_BLOCKS`` (whose hints the tool descriptions list).
REVIEWER_REPORT_FIELDS: tuple[str, ...] = (
    "accepted", "rationale",
    "title", "abstract", "sections", "key_findings", "figures", "tables",
)
#: The reviewer files no ``status``: its decision is the verdict fields themselves.
REVIEWER_STATUS_VALUES: tuple[str, ...] = ()

def _own_source(lookup: Any) -> str:
    """The source ``self:`` stands for in a reviewer's report: its lookup's own (a spawned reviewer's
    is its instance's, step 5), else the starting reviewer's (:data:`REVIEWER_SOURCE`)."""
    return getattr(lookup, "own_source", None) or REVIEWER_SOURCE


def reviewer_claims(report: ReviewerReport) -> dict[str, str | list[str]]:
    """The report's prose the grounding check reads: every field (a brief it hands a child is a
    report of its own, which grounds nothing: human ruling 2026-09-25)."""
    return report.prose_fields()


@dataclass
class ReviewerRender:
    """Renders a finalizing report inside ``turn_end`` and keeps what the graph needs afterwards.

    ``formats`` is the run's ``report_formats``: each of ``tex`` (LaTeX + PDF) and ``html`` (the page
    with provenance popovers) runs its own path only when listed, and one format's fault never
    stops another's. ``render``, ``compile`` and ``html`` hold the last attempt, so after the loop
    the graph reads the files and any renderer error from here rather than rendering again.
    ``ledger`` is the run's ``monitor.jsonl``, from which the page rebuilds each call's arguments.
    ``retirements`` reads the store products a unit of the run retired (``store.retire.retirements``), at
    each attempt, into ``retired``, which both formats list (module retire; none read without it).
    """

    report_dir: Path
    run_id: str
    formats: Sequence[str] = ("tex",)
    ledger: Path | None = None
    render: RenderResult | None = None
    compile: CompileResult | None = None
    html: HtmlResult | None = None
    attempts: int = 0
    retirements: Callable[[], list[Retirement]] | None = None
    retired: list[Retirement] = field(default_factory=list)

    def __call__(self, report: ReviewerReport, lookup: ReceiptLookup) -> list[str]:
        # Read first, for every format: the message to the human and the JSONL list them too.
        self.retired = list(self.retirements()) if self.retirements is not None else []
        if not {"tex", "html"} & set(self.formats):
            return []
        self.attempts += 1
        problems: list[str] = []
        if "tex" in self.formats:
            self.compile = None
            try:
                self.render = render_report(report, lookup, self.report_dir, run_id=self.run_id,
                                            own_source=_own_source(lookup), retired=self.retired)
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
                # Written only when no format has a problem this attempt: a page is never left for
                # a report the turn has not accepted.
                self.html = render_html(report, lookup, self.report_dir, run_id=self.run_id,
                                        ledger=self.ledger, own_source=_own_source(lookup),
                                        write=not problems, retired=self.retired)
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
    """Job ``route`` of the reviewer's report: a rationale, and every part of the report its parent
    receives (the human, at the root: step 6a row S, no assignee)."""
    problems: list[str] = []
    if not report.rationale.strip():
        problems.append("rationale is empty. State the evidence the decision rests on.")
    for name, present in (
        ("title", report.title.strip()),
        ("abstract", report.abstract.strip()),
        ("sections", report.sections),
        ("key_findings", report.key_findings),
    ):
        if not present:
            problems.append(
                f"{name} is empty. Write it: this report is the one your parent receives; for an "
                "incomplete analysis, say what was attempted and what blocked it."
            )
    return problems


def reviewer_render(turn: Any, report: ReviewerReport) -> list[str]:
    """Job ``render`` of the reviewer's report: a report to the human (a turn holding the run's render,
    the root's) is rendered and compiled in the run's formats (``ReviewerRender``), once every other
    job of the turn is clean."""
    render = turn.render
    if render is None:
        return []
    return render(report, turn.lookup)


def reviewer_turn_problems(
    report: ReviewerReport | None,
    *,
    lookup: ReceiptLookup,
    render: ReviewerRender | None = None,
) -> list[str]:
    """The reviewer's result report as its ``turn_end`` judges it (its class's jobs), texts. ``render``
    (the root's turn) runs only once every other problem is fixed."""
    from types import SimpleNamespace

    from auto_research.agents.report_jobs import class_jobs
    from auto_research.guard.jobs import RESULT, UnitTurn, run

    holder = SimpleNamespace(
        written_report=report, briefs={},
        provenance_check=lambda r: check_report_fields(reviewer_claims(r), lookup, own_source=_own_source(lookup)),
    )
    turn = UnitTurn(report=holder, lookup=lookup, render=render)
    return [p.text for p in run([(RESULT, report, class_jobs("reviewer_report"))], "turn_end", turn)]


# -- the reviewer's own tools -----------------------------------------------------------------

#: The reviewer reads papers through the shared reader (``agents/paper_tools.PaperReader``), the
#: librarian's path: the PDF itself attached, quotes checked against its text layer.
READ_PAPER_TOOL = "read_paper"

#: The description the reviewer's ``edit_report`` carries; its field prose comes from the model.
REVIEWER_EDIT_DESCRIPTION = (
    "Write plain text: the harness typesets the final report from it. Write a value a tool "
    "returned as its reference, {{handle#/key}}, which the runtime fills in and boxes; quote a value a tool "
    'printed as text, {{handle "exact text"}}; cite a whole result as {{handle}}; attribute a '
    'paper\'s value with its place, {{lib:p4 "value" Table 2}}. A number typed outside a citation is '
    'plain text and supports no finding. Place figures by their receipt handle, one "- handle" '
    "line under # figures."
)


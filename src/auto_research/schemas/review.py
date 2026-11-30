"""The report the reviewer files once per turn; the graph routes on its ``assign_to``."""

from typing import Annotated, Literal

from pydantic import Field

from auto_research.schemas.artifacts import Handle
from auto_research.schemas.base import MessageModel



class ReviewerSection(MessageModel):
    """One section of the reviewer's report: a heading and its prose."""

    heading: str = Field(description="The section heading, in plain text.")
    body: str = Field(
        description=(
            "The section's prose, in plain text. Separate paragraphs with a blank line and start a "
            "bullet line with '- '. Write symbols as Unicode (χ², ±, σ, ≲). Write a value a tool "
            "returned as its reference, {{handle#/key}}, which the runtime fills in; quote a value a "
            'tool printed as text exactly, {{handle "exact text"}}; cite a whole result as {{handle}}; attribute a '
            'paper\'s value with where it is, {{lib:p4 "value" Table 2}}. Refer to the k-th entry of `figures` as '
            "'Figure k' and the k-th entry of `tables` as 'Table k'."
        ),
    )


class ReviewerTable(MessageModel):
    """One table in the reviewer's report: either a receipt typeset whole, or rows you assemble.

    Fill exactly one form. A table a tool computed is cited by its receipt and typeset from the
    receipt's stored bytes; a table you build yourself (this work against a paper, say) is written
    as columns and rows, each numeric cell a value reference, a quote of a printed value, or a paper
    attribution.
    """

    caption: str = Field(description="The table caption, in plain text.")
    receipt: Handle | None = Field(
        default=None,
        description=(
            "For a table a tool computed: the handle of the data or result receipt holding it as "
            "delimited text (CSV or TSV). The harness typesets those bytes as they are. Leave "
            "columns and rows empty in this form."
        ),
    )
    columns: list[str] = Field(
        default_factory=list,
        description="For a table you build: the column headings, in plain text.",
    )
    rows: list[list[str]] = Field(
        default_factory=list,
        description=(
            "For a table you build: one list of cells per row, as many cells as there are columns. "
            "Write every numeric cell as the reference to the value a tool returned, {{handle#/key}}; "
            'a value a tool printed as text as a quote of it, {{handle "exact text"}}; or a paper\'s '
            'value as {{lib:p4 "value" Table 2}}.'
        ),
    )


#: Where the reviewer sends its report (human 2026-09-25). The reviewer is the sole I/O: every
#: team's work starts from a reviewer turn and returns to one.
Assignee = Literal["librarian", "analysts", "human"]


class ReviewerReport(MessageModel):
    """The one report the reviewer files per turn, through ``edit_report`` and ``turn_end``.

    The same form serves every decision, and what the content means follows ``assign_to`` (the
    webform shape, human 2026-09-24): to the librarian or the analysts, ``rationale`` is the verdict
    so far and the turn's ``follow_up`` brief (:class:`FollowUpBrief`, a report of its own on that
    edge, CLAUDE.md §9.8) is the task handed to that team; to the human, the header, sections,
    findings, figures and tables are the report the harness renders and sends. Every prose field is
    checked against receipts either way.

    The schema is **permissive** so a partial write mid-loop is legal; what each decision requires
    is ``turn_end``'s job (``agents/reviewer_tools.reviewer_turn_problems``). There is no
    references field: the runtime builds the bibliography from the paper and web receipts the
    report cites, which carry each document's title and persistent identifiers.
    """

    accepted: bool = Field(
        default=False,
        description=(
            "True when the analysis answers the request and agrees with the published research. False when "
            "it does not yet, or when an honest limitation stands; say which in rationale."
        ),
    )
    rationale: str = Field(
        default="",
        description="The evidence-grounded basis for the decision, citing the receipts it rests on.",
    )
    assign_to: Assignee | None = Field(
        default=None,
        description=(
            "Who receives this report. 'librarian': your follow_up brief is the research questions "
            "for a search (the literature, documentation, code, community practice). 'analysts': "
            "your follow_up brief is the analysis task, or the revision to make. 'human': "
            "the title, abstract, sections, findings, figures and tables are the report the human "
            "receives and discusses with you."
        ),
    )
    title: str = Field(default="", description="The final report's title, in plain text.")
    abstract: str = Field(
        default="",
        description=(
            "The final report's abstract: the question, what was done, what was found, and what "
            "limits it, in plain prose with every value it rests on a citation."
        ),
    )
    sections: list[ReviewerSection] = Field(
        default_factory=list,
        description="The final report's body, in reading order.",
    )
    key_findings: list[str] = Field(
        default_factory=list,
        description=(
            "The final report's findings, one self-contained statement each. For an incomplete "
            "analysis, state what was attempted and what blocked it, and keep only partial "
            "results that genuinely hold."
        ),
    )
    figures: list[Handle] = Field(
        default_factory=list,
        description=(
            "Figure receipts to place in the final report, in the order the prose refers to them "
            "as 'Figure 1', 'Figure 2', …. Pick them from the figure handles in your inputs."
        ),
    )
    tables: list[ReviewerTable] = Field(
        default_factory=list,
        description="Tables for the final report, referred to in the prose as 'Table 1', 'Table 2', ….",
    )

    def prose_fields(self) -> dict[str, str | list[str]]:
        """Every piece of prose in the report, keyed by the label a problem names it with.

        The one enumeration the quote check and the renderer both walk, in reading order, so a
        field cannot be rendered without having been checked. Table cells are joined per row with
        ``" | "``, which keeps each cell's bindings intact and names the row in a problem.
        """
        fields: dict[str, str | list[str]] = {
            "rationale": self.rationale,
            "title": self.title,
            "abstract": self.abstract,
        }
        for i, section in enumerate(self.sections, 1):
            fields[f"section {i} heading"] = section.heading
            fields[f"section {i}"] = section.body
        fields["key_findings"] = list(self.key_findings)
        for i, table in enumerate(self.tables, 1):
            fields[f"table {i} caption"] = table.caption
            if table.columns:
                fields[f"table {i} columns"] = " | ".join(table.columns)
            for j, row in enumerate(table.rows, 1):
                fields[f"table {i} row {j}"] = " | ".join(row)
        return {name: value for name, value in fields.items() if value}


class FollowUpBrief(MessageModel):
    """The reviewer's brief to the team its report assigns (the ``follow_up`` brief of its turn,
    CLAUDE.md §9.8): the research questions for the librarian, or the analysis task for the analysts,
    handed to that team verbatim. A brief prescribes; it makes no claim and grounds nothing
    downstream."""

    follow_up: str = Field(
        min_length=1,
        description=(
            "The task handed to the team you assign, verbatim: the research questions to answer, or "
            "the analysis steps to run with the targets and the data-source priority. For a "
            "capability the toolkit lacks, state what to measure and on which data, and leave the "
            "build choice to the analyst team."
        ),
    )


class OverseerVerdict(MessageModel):
    """The overseer's verdict on one hand-out of work (a ``spawn`` or an ``ask``), filed through its
    own ``turn_end`` (opt-in per run, user rulings 2026-11-30): ``approved`` lets the hand-out go; a
    rejection's ``reasons`` reach the unit that handed it out as its tool's answer, so it may revise
    and resubmit. It judges how the work is cut, never the science; it makes no claim and cites
    nothing."""

    approved: bool = Field(description="true lets the hand-out go as written; false returns it to its caller.")
    reasons: str = Field(
        min_length=1,
        description=("Why: with false, what to change in the brief or the grant, specific enough to act "
                     "on; with true, what makes the cut sound, in a sentence or two."),
    )

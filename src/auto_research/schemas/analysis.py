"""Analysis task and report messages."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from auto_research.schemas.base import MessageModel
from auto_research.schemas.figures import FiguredReport
from auto_research.schemas.search import SearchResult
from auto_research.schemas.toolspec import RecordPart, TypedItem, Word


NonEmptyStr = Annotated[str, Field(min_length=1)]


class AnalystReport(FiguredReport):
    """Worker or lead analysis output.

    Extends :class:`FiguredReport`, so it carries ``cited_figures`` (the catalog handles the
    author selects) and the runtime-resolved, ordered ``figures`` (Figure 1 = ``figures[0]``);
    the prose refers to figures as "Figure 1", "Figure 2", … in ``cited_figures`` order (V-4).

    ``summary`` defaults to empty (A5, 2026-10-18): the report is edited as one text document, so
    a draft with findings and no summary yet is legal; ``turn_end`` refuses an empty summary.
    """

    summary: str = Field(
        default="",
        description=(
            "A briefing of 3–5 sentences: what was asked, what was done, the headline result "
            "and the outcome. The results themselves go in findings. Refer to figures as "
            '"Figure 1", "Figure 2", … in cited_figures order.'
        )
    )
    findings: list[str] = Field(
        default_factory=list,
        description=(
            "The results: one item per result, each a self-contained statement whose values are "
            "citations ({{handle#/key}}, {{handle \"exact text\"}}); cite what a statement "
            "without a value rests on as {{handle}}. Every measured value, table row and "
            "comparison belongs here."
        ),
    )
    uncertainty: str | None = Field(
        default=None, description="The dominant uncertainties / caveats (optional)."
    )
    rework: bool = Field(
        default=False,
        description=(
            "Set true to send the analysts back for one more round instead of concluding. "
            "When true, say why in rationale and write what the analysts do next as your "
            "what_to_probe brief; when false, this report is the analysis result and needs summary, "
            "findings and status."
        ),
    )
    """Lead-only. The analysis lead's decision rides on its report rather than on a separate
    form: the report IS the decision, exactly as it is for an analyst (A3)."""
    rationale: str | None = Field(
        default=None,
        description=(
            "Why another round is warranted — the evidence gap or disagreement that one more "
            "pass would close. Required when rework is true."
        ),
    )
    status: Literal["succeeded", "failed", "needs_human"] = Field(
        default="failed",
        description=(
            "Declare the outcome of YOUR work: 'succeeded' when you completed it and findings hold "
            "its results, 'failed' when you could not. An honest 'failed' is a correct, penalty-free answer — never "
            "fabricate a result to force 'succeeded'. Say in the summary what blocked you and "
            "what a person would need to do about it."
        ),
    )
    """The terminal state, **declared by the agent** (F9, 2026-09-09).

    Two values, and the default is ``failed``: a report nobody filled in has not succeeded at
    anything, and the harness must never infer success from silence. Before F9 the values were
    ``ok``/``failed``/``needs_human`` with ``ok`` as the default, so an unwritten report defaulted
    to claiming completion.

    ``needs_human`` is **not offered to a worker**, and that is enforced by the tool surface rather
    than by the type (A3). It was removed from this schema entirely in F9 because headless —
    the condition every benchmark batch has run under — `ask_human` is not in a graph role's tool
    list, so the state was unreachable by the route it names, while [A20] shows the *label* being
    filed for a reason that was not a human block at all (the lead wanted a worker rerun, the only
    open form was a terminal, and the run recorded a human-request that never happened). A worker
    that genuinely needs a person says so in ``summary``, which is where a reader looks anyway.

    It returns here for the **lead**, whose terminal is a cycle decision rather than a worker's
    outcome, and whose report the reviewer reads as such. One class serves both roles and
    ``edit_report`` declares only the values that role may file, so a worker still cannot express
    it — the same belt-and-suspenders shape as ``author_chain``'s required first link: the surface
    makes it ungeneratable, and the handler validates anyway."""


class ProbeBrief(MessageModel):
    """The lead's brief to the workers (the ``what_to_probe`` brief of its turn, CLAUDE.md §9.8): what
    they do in the next round, handed to every worker verbatim when its report files ``rework``. A
    brief prescribes; it makes no claim and grounds nothing downstream."""

    what_to_probe: str = Field(
        min_length=1,
        description=(
            "What the analysts do next, in their own terms. This text reaches every worker verbatim "
            "as their next instruction."
        ),
    )


class JobInput(TypedItem):
    """One line of a job brief's ``start_from`` (row RC2): a receipt for the receiver to open, by
    handle, or a store record as the catalog query lists it. Exactly one of the two."""

    handle: Word | None = Field(default=None, description="A receipt of this run, by its handle.")
    store: RecordPart | None = Field(default=None, description="The store holding the object.")
    bucket: RecordPart | None = Field(default=None, description="The object's bucket.")
    key: RecordPart | None = Field(default=None, description="The object's key.")
    version_id: RecordPart | None = Field(default=None, description="The object version to read.")

    @model_validator(mode="after")
    def _one_kind(self) -> "JobInput":
        record = [part is not None for part in (self.store, self.bucket, self.key, self.version_id)]
        if not ((self.handle is not None and not any(record)) or (self.handle is None and all(record))):
            raise ValueError(
                'name one start: {"handle": "<receipt handle>"} for a receipt to open, or a store record '
                '{"store": ..., "bucket": ..., "key": ..., "version_id": ...} as the catalog query lists it')
        return self


class JobBrief(MessageModel):
    """The brief of a job (row RC2; CLAUDE.md §9.8): the bounded question one unit asks another with
    ``ask``, judged once at the ask (its consumption milestone) and handed to the receiver as its turn's
    input receipt. A brief prescribes; it makes no claim and grounds nothing: the handles it names are
    for the receiver to open, never admitted to its citable scope."""

    question: NonEmptyStr = Field(description="The bounded question, in prose.")
    wanted: NonEmptyStr = Field(description="What the answer must hold: the quantity, its form, its unit.")
    start_from: list[JobInput] = Field(
        default_factory=list,
        description="Receipts to open and store records to read first, one per line; may be empty.",
    )


class TaskBrief(MessageModel):
    """A task brief (row 6a N; CLAUDE.md §9.8): the whole task a parent hands its child with ``spawn``
    or ``rebrief``, judged once at the call (class ``brief``) and handed to the child as its turn's input
    receipt. A brief prescribes; it makes no claim and grounds nothing: the handles it names are for the
    child to open, never admitted to its citable scope."""

    brief: NonEmptyStr = Field(description="The child's whole task: what to find, its inputs, what to report.")


class AnswerReport(MessageModel):
    """The report a unit files on a job it was asked (row RC2): the job's answer, filed with
    ``write_report`` and ``turn_end`` in a turn of its own, beside its result report, which stands as
    filed. Every value ``answer`` and ``findings`` rest on is a citation, as in every result report;
    a figure is cited by its receipt handle."""

    status: Literal["succeeded", "failed"] = Field(
        default="failed",
        description="succeeded when the answer holds what the job wants; failed when it cannot, saying why.",
    )
    answer: str = Field(
        default="",
        description="The answer in prose, each value a citation; with failed, why it cannot be answered.",
    )
    findings: list[str] = Field(
        default_factory=list,
        description="One item per result the answer rests on, each citing its receipts.",
    )


class AnalysisTask(MessageModel):
    """Work item sent to analyst workers."""

    question: NonEmptyStr
    instructions: str | None = None
    literature: list[SearchResult] = Field(default_factory=list)
    previous_report: AnalystReport | None = None

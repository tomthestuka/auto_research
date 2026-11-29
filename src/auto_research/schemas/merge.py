"""Phase-2 tool-authoring flow messages: the gate report, the co-lead review, and the
``propose_and_pr`` result.

These types make the rework loop legible end-to-end (CLAUDE.md §9.3/§9.4/§9.9). The
deterministic gate emits a :class:`GateReport` (machine-readable, fed back to the author
on rejection); the provider-decorrelated co-lead emits a :class:`ToolReviewVerdict`; and
``merge_flow.propose_and_pr`` returns a :class:`MergeFlowResult`. In step 2 the gate and
review hooks are stubs that pass; steps 3/4 fill them in — but the protocol is typed now.
"""

from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, model_validator

from auto_research.schemas.base import MessageModel


NonEmptyStr = Annotated[str, Field(min_length=1)]


class CheckResult(MessageModel):
    """One gate check result. ``detail`` is the machine-readable reason the author reads
    when a check fails (Layer A = generic gate, Layer B = the tool's own committed tests).
    """

    name: NonEmptyStr
    layer: Literal["A", "B"]
    passed: bool
    detail: str = ""


#: The gate's CI pipeline: its own jobs, in the order a report lists them. Every one is required: the
#: orchestration holds this list (``sandbox.gate`` maps each check to its job), and nothing a toolkit
#: declares removes a job; the toolkit's declared jobs (its ``ci.yaml``, bound at the launch, step 6
#: K3) follow them on the report as ``toolkit.<name>``, each required too.
GATE_JOBS: tuple[str, ...] = (
    "change_scope",      # what the change may touch, and that it stays as judged while the tests run
    "environments",      # each environment definition the change touches or its packages name
    "no_fabrication",    # the no-fabrication scan of every changed file
    "structural",        # a test, a manifest entry, manifest keys and the one manifest literal
    "minting",           # argument kinds, return roles, figure shape, the dynamic return check (G15): every result mintable
    "tests",             # the change's own tests, twice, every one run and passed, the same outcomes
    "regression",        # each package's earlier fast tests, once
)


def required_jobs(declared: Sequence[str] = ()) -> list[str]:
    """Every job a report lists, in order: :data:`GATE_JOBS`, then each of the toolkit's ``declared``
    jobs (by name, as its ``ci.yaml`` declares them) as ``toolkit.<name>``."""
    return [*GATE_JOBS, *(f"toolkit.{name}" for name in declared)]


def jobs_pass(jobs: Sequence["GateJob"], declared: Sequence[str] = ()) -> bool:
    """The verdict the jobs give: every required job listed (ours and the toolkit's ``declared`` ones,
    :func:`required_jobs`), none failed, and the tests job passed."""
    return ([j.name for j in jobs] == required_jobs(declared) and all(j.status != "fail" for j in jobs)
            and any(j.name == "tests" and j.status == "pass" for j in jobs))


class GateJob(MessageModel):
    """One job of the gate's CI pipeline (``sandbox.gate.JOBS``): its status, why, and the checks it
    ran. ``fail`` names its failing checks; ``skip`` says why it did not run. Frozen: a job's verdict
    is the gate's, never edited after."""

    model_config = ConfigDict(frozen=True)

    name: NonEmptyStr
    status: Literal["pass", "fail", "skip"]
    reason: str = ""
    checks: list[str] = Field(default_factory=list)


class GateReport(MessageModel):
    """The deterministic gate's verdict (CLAUDE.md §9.4) — the arbiter, not an LLM opinion.

    ``report_hash`` seeds the §9.9 atomic-commit message (`ToolSpec` id + gate-report
    hash). The step-2 stub returns ``passed=True`` with empty layers.

    ``findings`` are *non-failing* observations the mechanical gate records but cannot
    decide on its own — the literal-data-array / ebin landmine and other intent-laden
    code patterns (§9.4). They do **not** flip ``passed``; the provider-decorrelated
    co-lead reviewer (step 4) judges their intent. Keeping them off ``passed`` is what
    makes the gate high-precision: it auto-fails only the unambiguous, and defers the
    rest to the second, independent check.
    """

    passed: bool
    jobs: tuple[GateJob, ...] = ()
    """The pipeline's jobs in order, every one required; the gate derives ``passed`` from them. A
    tuple of frozen jobs, so the verdict the validator checked stays the one the report carries."""
    declared: tuple[str, ...] = ()
    """The toolkit's declared jobs the gate ran (its ``ci.yaml`` as the launch bound it), by name:
    each is required on ``jobs`` as ``toolkit.<name>`` after the pipeline's own."""
    layer_a: list[CheckResult] = Field(default_factory=list)
    layer_b: list[CheckResult] = Field(default_factory=list)
    findings: list[CheckResult] = Field(default_factory=list)
    reason: str = ""
    report_hash: str = ""
    manifest: dict[str, str] | None = None
    base: str = ""
    """The ``HEAD`` commit the judged files sit on (and Layer B's export was written from); the
    commit must land on exactly this parent."""
    infrastructure: Literal["", "passing", "recurring"] = ""
    """A failure whose cause lies outside the change (its ``infrastructure.*`` checks name it): the CI
    pipeline's throwaway store did not start (``passing``, worth another run), or the real store did
    not answer (``recurring``, until a human acts). Empty when the change itself was judged."""
    """Every file the gate judged, by path: its sha256, or ``deleted``. ``approve_edit`` commits
    exactly these and refuses when any changed after the gate ([G3]: a test writing into the
    worktree, or a file swapped in before the commit, would otherwise land unjudged)."""

    @model_validator(mode="after")
    def _passed_is_the_jobs_verdict(self) -> "GateReport":
        """A pass is the jobs' verdict: ``passed=True`` needs every required job listed, none failed
        and the tests job passed; a report listing its jobs states the verdict they give."""
        if (self.passed or self.jobs) and self.passed != jobs_pass(self.jobs, self.declared):
            raise ValueError(f"passed={self.passed} disagrees with the jobs "
                             f"{[(j.name, j.status) for j in self.jobs]} (every job of "
                             f"{required_jobs(self.declared)} listed, none failed, the tests job passed)")
        return self


class ToolReviewVerdict(MessageModel):
    """The provider-decorrelated co-lead's code-review verdict (CLAUDE.md §9.3 step 4).

    Distinct from the research :class:`~auto_research.schemas.review.ReviewerReport`: this
    is code review only. ``checks_adequate`` is the co-lead's most leveraged judgement —
    are the Layer-B checks the right ones and strict enough (§9.4). ``issues`` are the
    specific fixes fed back to the author on rejection. ``commit_summary`` is the one-line,
    imperative commit subject the co-lead drafts when approving — it becomes the §9.9 atomic
    commit message (``approve_edit`` falls back to the tool name if it is empty).
    """

    approved: bool
    rationale: NonEmptyStr
    issues: list[str] = Field(default_factory=list)
    # ``None``: a rejection whose co-lead left it unset (row RC0 review), filed as unset, never as true.
    checks_adequate: bool | None = True
    commit_summary: str = ""  # one-line imperative commit subject, set when approving (§9.9)


class MergeFlowResult(MessageModel):
    """Outcome of ``merge_flow.propose_and_pr`` (CLAUDE.md §9.3).

    ``status``:
    - ``committed`` — gate-pass ∧ co-lead review-pass; one atomic commit landed on
      ``branch`` (the commit itself is step 6; step 2 returns a placeholder ``commit_sha``).
    - ``failed`` — a rework cap was exhausted without a mergeable tool; the lead raises to
      the human for instructions (§9.7). **No commit, no fabrication.**
    - ``needs_human`` — the flow is blocked on a human clarification that is unanswered.
    """

    tool_spec_id: NonEmptyStr
    status: Literal["committed", "failed", "needs_human"]
    branch: str | None = None
    commit_sha: str | None = None
    gate_report: GateReport | None = None
    review: ToolReviewVerdict | None = None
    reason: str = ""
    #: A machine-readable cause beside ``reason`` for a failure outside the coder's work:
    #: ``start_failed`` (the coding program did not start; an infrastructure fault, costing no
    #: submission), else ``None``.
    cause: Literal["start_failed"] | None = None

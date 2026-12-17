"""Provider-decorrelated co-lead review — Phase 2 step 4 (CLAUDE.md §9.3/§9.4).

``make_review_hook`` builds the default ``ReviewHook`` that ``merge_flow.propose_and_pr``
drives the L3 rework loop against. It is the **second, independent** check on a merge
candidate: the deterministic gate (``gate.run_gate``) is the door; this review is the
pre-filter the door also requires (commit ⇔ gate-pass ∧ co-lead review-pass).

The review is routed *from config* to an ``analyst_colead`` member whose **provider differs
from the Claude author's** (``select_decorrelated_member``, and in a run the holder's pipeline layout,
``select_pipeline_pair``) — so a tool is never approved by its own model family. The co-lead is a unit
(``units.colead``, row C1): it reads the author's diff and the gate report, runs the submitted tree in
its own jailed shell (no network) and files a :class:`~auto_research.schemas.merge.ToolReviewVerdict`
through its own ``turn_end`` (code review only; never the science finding, never a merge).

This module owns the worktree IO (the diff bundle, the verdict's binding) and the decorrelation
policy; the review turns live in ``units.colead``. Heavy imports are deferred into the functions,
mirroring ``merge_flow``, so importing the sandbox package never pulls the agent stack.
"""

from __future__ import annotations

import subprocess
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from auto_research.sandbox.gate import collect_targets
from auto_research.schemas import GateReport, ToolReviewVerdict, ToolSpec

if TYPE_CHECKING:  # runtime imports are deferred to avoid an import cycle
    from auto_research.models import ModelGroupHandle, ModelHandle

ReviewHook = Callable[[Path, ToolSpec, GateReport], Awaitable[ToolReviewVerdict]]

# Per-file ceiling on the diff bundle so a large authored file cannot blow the co-lead's
# context; the rest is elided with a marker (the reviewer can read_file the full text).
_DIFF_FILE_CAP = 20_000


# ----------------------------------------------------------------------------
# Decorrelation policy (the trust boundary — author.provider ≠ reviewer.provider)
# ----------------------------------------------------------------------------


def select_decorrelated_member(group: "ModelGroupHandle", author_provider: str) -> "ModelHandle":
    """Pick the ``analyst_colead`` member whose provider differs from the author's (§9.3).

    The author is the Claude SDK, so the reviewer must not be Anthropic — two independent
    checks, not one provider checking its own family. Raises ``ValueError`` when no eligible
    member exists: a co-lead that shares the author's provider is a broken trust boundary and
    must fail loudly, not silently let Claude review Claude.
    """
    for handle in group.handles:
        if handle.config.provider != author_provider:
            return handle
    raise ValueError(
        f"analyst_colead has no member with provider != author provider {author_provider!r}; "
        "the co-lead review must be provider-decorrelated from the author (CLAUDE.md §9.3). "
        f"Fix: add a member whose provider is not {author_provider!r} to the analyst_colead role "
        "in config/models.yaml (e.g. a GPT member when the author/coder is Anthropic)."
    )


class PipelinePair(NamedTuple):
    """A coding pipeline's layout (CLAUDE.md §9.7 Kind B, row K6): the ``coder`` member (its
    ``RoleModelConfig``) and the ``analyst_colead`` member (its ``ModelHandle``)."""

    coder: Any
    colead: Any


class PipelineVendorRefused(ValueError):
    """A coding pipeline whose vendors break a rule of §2.8; the message names the members that pass."""


def _pair_text(pair: PipelinePair) -> str:
    return (f"coder {pair.coder.name} ({pair.coder.provider}) with colead {pair.colead.config.name} "
            f"({pair.colead.config.provider})")


def pipeline_pairs(holder_provider: str) -> list[PipelinePair]:
    """Every (coder, co-lead) pair of ``config/models.yaml`` that passes the three vendor rules for a
    holder whose model member is from ``holder_provider`` (ruling 8, 2026-11-28): coder ≠ holder,
    co-lead ≠ holder, coder ≠ co-lead, vendor read as the configured provider. In member order, coder
    first, so the first is the default pair (ruling Q3)."""
    from auto_research.models import resolve

    coders = [h.config for h in resolve("coder").handles]
    coleads = list(resolve("analyst_colead").handles)
    return [PipelinePair(coder, colead) for coder in coders for colead in coleads
            if len({holder_provider, coder.provider, colead.config.provider}) == 3]


def select_pipeline_pair(holder_provider: str, *, coder: str | None = None, colead: str | None = None,
                         holder: str = "the holder") -> PipelinePair:
    """The layout a holder's chain opens with (CLAUDE.md §9.7 Kind B, row K6): the first pair of
    :func:`pipeline_pairs` whose coder is the member named ``coder`` and whose co-lead is the member
    named ``colead`` (``None``: any). Raises :class:`PipelineVendorRefused` naming the rule a named
    pair breaks and every pair that passes."""
    from auto_research.models import resolve

    for role, name in (("coder", coder), ("analyst_colead", colead)):
        members = [h.config.name for h in resolve(role).handles]
        if name is not None and name not in members:
            raise PipelineVendorRefused(f"{name} is not a member of the {role} role; its members are "
                                        f"{', '.join(members)}")
    passing = pipeline_pairs(holder_provider)
    for pair in passing:
        if coder in (None, pair.coder.name) and colead in (None, pair.colead.config.name):
            return pair
    named = [f"coder {coder}" if coder else None, f"colead {colead}" if colead else None]
    asked = " with ".join(n for n in named if n) or "the configured members"
    rules = ("the coder, the co-lead and the holder each come from a different vendor (coder ≠ holder, "
             "co-lead ≠ holder, coder ≠ co-lead)")
    if passing:
        raise PipelineVendorRefused(
            f"{asked} cannot run {holder}'s coding pipeline ({holder} is {holder_provider}): {rules}. "
            "Pairs that pass: " + "; ".join(_pair_text(p) for p in passing))
    raise PipelineVendorRefused(
        f"no pair of the coder and analyst_colead roles can run {holder}'s coding pipeline ({holder} is "
        f"{holder_provider}): {rules}. Add a member of another vendor to config/models.yaml")


def holder_provider(definition: Any) -> str:
    """The vendor a unit of ``definition`` runs on: its ``model``'s member (``<role>/<member>``), else
    its role's first member (step 6a row S: every seat names its member; no rule picks one by index)."""
    from auto_research.models import resolve

    return resolve(definition.model).handles[0].config.provider


def check_author_reviewer_decorrelation() -> None:
    """Launch-time preflight (CLAUDE.md §9.7 Kind B, row K6): every unit definition holding a coding pipeline
    grant (``grant.author_tools``), each template a spawn runs and each starting seat of the launch with its
    edits (``units.definitions.launch_definitions``: the default topology's coordinator holds its grant as
    a seat edit), has at least one (coder, co-lead) pair passing the three vendor rules against the member
    it runs on, so a run cannot start with a grant it can never use; and the coder has a co-lead of another vendor
    (the trust boundary of every pipeline, CLAUDE.md §9.3). A pure config check, registered in
    ``auto_research.preflight`` and run before any LLM is constructed. Resolving the roles also
    validates they are present and well-formed (registry ``REQUIRED_ROLES``). Each seat's own member
    is checked with the launch's seats (``units.seats.seat_definitions``)."""
    from auto_research.models import resolve
    from auto_research.units.definitions import launch_definitions, pipeline_grant_problem, units_dir

    author_provider = resolve("coder").handles[0].config.provider
    select_decorrelated_member(resolve("analyst_colead"), author_provider)  # raises if none
    if not any(units_dir().glob("*.yaml")):
        return  # a configuration holding no definition grants no pipeline (preflight ``unit_definitions`` refuses it)
    # Definitions that do not load are refused here, naming them (``DefinitionError``), never read as none.
    for name, definition in launch_definitions().items():
        if definition.author_toolkit and pipeline_grant_problem(definition) is None:
            select_pipeline_pair(holder_provider(definition), holder=name)


# ----------------------------------------------------------------------------
# Diff bundle — exactly the *_utils source the author added/changed in the worktree
# ----------------------------------------------------------------------------


def _git(worktree: Path, *args: str) -> str:
    from auto_research.sandbox.gate import _clear_index_lock

    try:
        out = subprocess.run(
            ["git", *args], cwd=str(worktree), capture_output=True, text=True, check=True,
            errors="surrogateescape", timeout=300,  # a byte that is not UTF-8 is shown; a hang is an error
        )
    except subprocess.TimeoutExpired:
        _clear_index_lock(Path(worktree))
        raise
    return out.stdout


def _truncate(text: str) -> str:
    if len(text) <= _DIFF_FILE_CAP:
        return text
    return text[:_DIFF_FILE_CAP] + f"\n… [truncated — {len(text):,} chars total; use read_file]"


def build_diff_bundle(worktree: Path, target: Any = None) -> str:
    """Render the new/changed ``*_utils`` files and environment definitions as one review artifact.

    Reuses ``gate.collect_targets`` for the file set (every changed file under a ``*_utils``
    package — ``.py`` and other text such as shell scripts): a new (untracked) file is shown
    in full; a modified file is shown as its unified ``git diff``. Mirrors the gate's view, so
    the co-lead judges exactly the lines the gate scanned. ``target``: the toolkit the change is to
    (a ``ToolkitContract``, the session's; ``None`` only run by hand, ``gate._target``).
    """
    from auto_research.sandbox.gate import collect_deleted

    worktree = Path(worktree)
    targets = collect_targets(worktree, target)
    deleted = collect_deleted(worktree, target)
    if not targets and not deleted:
        return "(no toolkit changes detected in the worktree)"

    parts: list[str] = [f"### DELETED FILE: {rel}" for rel in deleted]
    for path in sorted(targets, key=lambda p: str(p)):
        rel = str(path.relative_to(worktree))
        added = targets[path]
        if added is None:  # new / untracked file → full content
            try:
                body = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                body = f"<unreadable as text: {type(exc).__name__}>"
            lang = "python" if rel.endswith(".py") else ("bash" if rel.endswith(".sh") else "")
            parts.append(f"### NEW FILE: {rel}\n```{lang}\n{_truncate(body)}\n```")
        else:  # modified tracked file → unified diff
            diff = _git(worktree, "diff", "--text", "--unified=3", "--", rel).strip()
            parts.append(f"### MODIFIED: {rel}\n```diff\n{_truncate(diff)}\n```")
    return "\n\n".join(parts)


# ----------------------------------------------------------------------------
# The verdict's binding (row K2; CrossAudit's I7): the exact change it judged
# ----------------------------------------------------------------------------


class ReviewBinding(NamedTuple):
    """What a co-lead verdict is bound to: the changeset's manifest (``gate.changeset_manifest``, each
    judged file's mode and hash; ``None`` for a tree that is no repository, a test double) and the
    change's patch id against its base (``merge_queue.patch_id``; ``None`` when the base is unknown).
    A commit holds exactly the manifest; a landing onto a moved base keeps the verdict only while the
    patch id is the same (a clean rebase), else asks the co-lead again."""

    manifest: dict[str, str] | None
    patch_id: str | None


#: The manifest a tree unreadable at review gets: no commit can match it.
UNREADABLE_AT_REVIEW = {"<unreadable at review>": ""}


def bind_review(worktree: Path, base: str | None, target: Any = None) -> ReviewBinding:
    """The binding of a verdict given now over ``worktree`` (its change against ``base``). Never a
    silent off-switch: a real repository that cannot be read binds :data:`UNREADABLE_AT_REVIEW`."""
    from auto_research.sandbox.gate import changeset_manifest
    from auto_research.sandbox.merge_queue import change_patch, patch_id

    worktree = Path(worktree)
    try:
        manifest: dict[str, str] | None = changeset_manifest(worktree, target)
    except (subprocess.CalledProcessError, FileNotFoundError, NotADirectoryError, subprocess.TimeoutExpired):
        manifest = dict(UNREADABLE_AT_REVIEW) if (worktree / ".git").exists() else None
    except (OSError, ValueError):
        manifest = dict(UNREADABLE_AT_REVIEW)
    pid: str | None = None
    if base and manifest is not None and manifest != UNREADABLE_AT_REVIEW:
        try:
            pid = patch_id(change_patch(worktree, base))
        except (RuntimeError, OSError):
            pid = "<unreadable at review>"
    return ReviewBinding(manifest, pid)


# ----------------------------------------------------------------------------
# The default ReviewHook
# ----------------------------------------------------------------------------


class ReviewFailure(NamedTuple):
    """A co-lead review that ended in a model failure, as :func:`review_failure` classifies it."""

    what: str  # how the review failed, as the holder reads it after "The co-lead review "
    passing: bool  # a cause outside the change likely to pass: the review stage retries it
    unfiled: bool  # the review turn ended without a filed verdict (``roles.VerdictUnfiled``)
    cause: str  # the underlying error, ``<type>: <message>`` (300 characters at most)


def review_failure(exc: BaseException) -> ReviewFailure | None:
    """Classify a co-lead review's failure (``AuthoringSession.review_stage`` retries a passing one;
    ``agents.react._colead_failure`` words it for the holder). ``None`` for anything but a
    :class:`~auto_research.agents.roles.ModelCallFailed`, and for an account-wide one (ruling (c): the
    account's, raised as it is).

    Passing: a review turn that ended unfiled on a vendor's transient stop or on its shell or CI store
    not starting (row C1-fix), or a model call whose cause is a transient provider error
    (``models.retry.is_transient_provider_error``: overload, rate, an unreachable vendor). Likely to
    recur: a refusal, a budget spent without filing, a model call that fails before the vendor, and a
    call past its backstop (``AttemptTimeout``, user ruling 2026-12-02)."""
    from auto_research.agents.roles import ModelCallFailed, VerdictUnfiled
    from auto_research.models.providers._streaming import AttemptTimeout
    from auto_research.models.retry import is_transient_provider_error

    if not isinstance(exc, ModelCallFailed) or exc.account_wide:
        return None
    cause = f"{type(exc.cause).__name__}: {str(exc.cause)[:300]}"
    if isinstance(exc, VerdictUnfiled):
        return ReviewFailure(f"ended without a verdict: {exc.reason}",
                             exc.stop in ("transient", "infrastructure"), True, cause)
    return ReviewFailure(f"did not run: its vendor did not answer ({cause})",
                         is_transient_provider_error(exc.cause, exc.provider)
                         and not isinstance(exc.cause, AttemptTimeout), False, cause)


class ReviewSetupError(RuntimeError):
    """The co-lead review could not be set up — a configuration fault (no co-lead role, no member
    decorrelated from the author, an injected co-lead sharing the author's provider, a web source
    that cannot be built). Raised as what it is, never as an unreadable changeset (C3c), so it
    ends the run like any configuration fault."""




def make_review_hook(
    colead: Any | None = None,
    *,
    author_provider: str,
    monitor: Any | None = None,
    allow_correlated: bool = False,
    target: Any = None,
    colead_member: str | None = None,
) -> ReviewHook:
    """The review hook of a session built outside a run's pipeline (a test's, a benchmark's: a run's
    pipeline hands each link its own co-lead unit, ``units.colead.open_link_colead``, row C1).

    ``colead`` — a co-lead unit (:class:`~auto_research.units.colead.AnalystColeadAgent`); when ``None``
    one is built from config, routed to the member ``colead_member`` names, else to the first decorrelated
    from ``author_provider``. An injected co-lead is still asserted to be decorrelated (the trust boundary
    holds either way). Each review is one keyed turn of that unit over the submitted tree
    (``units.colead.LinkReviews``).

    ``allow_correlated`` permits a co-lead that shares ``author_provider``, which the trust
    boundary otherwise refuses. It exists for one purpose: measuring what provider decorrelation
    is worth, by running the same brief with a same-provider reviewer and comparing. It is off by
    default, no production caller sets it, and the launch preflight still asserts the configured
    roles are decorrelated, so enabling it cannot change how a research run behaves. A correlated
    review records a ``review.correlated`` event rather than passing silently, because a verdict
    reached under it does not carry the guarantee the same verdict carries in production.

    ``target`` is the toolkit the reviewed change is to (a ``ToolkitContract``, the authoring
    session's), whose packages the co-lead's diff bundle shows; ``None`` only for a hook built by
    hand (``toolkit_contract.pipeline_toolkit``).
    """
    def set_up() -> Any:
        """The co-lead chosen and wired at the first review, a fault raised as :class:`ReviewSetupError`."""
        from auto_research.toolkit_contract import pipeline_toolkit
        from auto_research.units.colead import AnalystColeadAgent, standalone_reviews

        agent = colead
        try:
            if agent is None:
                from auto_research.models import resolve

                group = resolve("analyst_colead")
                named = [h for h in group.handles if h.config.name == colead_member]
                if colead_member is not None and not named:
                    raise ValueError(f"{colead_member} is not a member of the analyst_colead role")
                if named and named[0].config.provider == author_provider and not allow_correlated:
                    raise ValueError(f"the co-lead {colead_member} shares the author's provider "
                                     f"{author_provider!r}; the review must be provider-decorrelated (§9.3)")
                handle = (
                    named[0] if named
                    else group.handles[0] if allow_correlated
                    else select_decorrelated_member(group, author_provider)
                )
                agent = AnalystColeadAgent(model=handle, monitor=monitor)
            else:
                prov = getattr(getattr(getattr(agent, "model", None), "config", None), "provider", None)
                if prov is not None and prov == author_provider and not allow_correlated:
                    raise ValueError(
                        "injected co-lead shares the author's provider "
                        f"{author_provider!r}; the review must be provider-decorrelated (§9.3). "
                        "A measurement that deliberately correlates them passes allow_correlated=True."
                    )
            return standalone_reviews(agent, target=target if target is not None else pipeline_toolkit(),
                                      monitor=monitor, author_provider=author_provider,
                                      allow_correlated=allow_correlated)
        except Exception as exc:
            raise ReviewSetupError(f"choosing the co-lead failed: {type(exc).__name__}: {exc}") from exc

    held: list[Any] = []

    async def run_review(worktree: Path, tool_spec: ToolSpec, gate: GateReport, **kwargs: Any) -> ToolReviewVerdict:
        if not held:
            held.append(set_up())
            run_review.reviewer = held[0].reviewer  # type: ignore[attr-defined]
        return await held[0](worktree, tool_spec, gate, **kwargs)

    run_review.reviewer = None  # type: ignore[attr-defined] — the member giving the verdicts, once chosen
    return run_review

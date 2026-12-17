"""The merge queue: authoring sessions land on a toolkit one at a time (Phase 3 step 6, row K2).

Each open coding link works in a git worktree of its own (``authoring/<toolkit>/<link>/tree``) on a
branch of its own (``ar/<run>/<link>``), taken off the authoring branch's tip ``B0``. A session that
passed acceptance (the CI pipeline at ``B0`` and the co-lead's verdict, bound to the changeset's
manifest and patch id) lands under an exclusive ``flock`` on ``<DATA_DIR>/locks/toolkit-<name>.lock``,
shared by every run on that data dir and released by the kernel when its holder dies:

    H := the authoring branch's tip
    H = B0  -> commit on the session branch, fast-forward the root checkout to it
    H != B0 -> the change re-applied onto H (``git apply --3way``)
               conflict    -> the lock released; the tree at H holding the conflict; back to the coder,
                              no credit and no submission spent (:class:`LandingReturned`)
               clean       -> the CI pipeline again at H; the co-lead again only when the change's patch
                              id differs from the reviewed one; then commit and fast-forward

The root checkout only ever moves by ``merge --ff-only``; no coder writes it. ``pipeline.land.intent``
is written before the fast-forward and ``pipeline.land`` after it, so a resume can tell a landing cut
between the two (row K8 adopts the intent). Runtime git (P2 §9.9): application code acting on the
toolkit, never on this repository, never on the trusted branch.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, NamedTuple

from auto_research.sandbox.coder.events import emit

#: Longest one git call may take (a toolkit tree is small; a hang is an error, not work).
_GIT_TIMEOUT_S = 300
#: Seconds between attempts at a lock another landing holds.
LOCK_POLL_S = 0.2
#: The prefix of every session branch: ``ar/<run>/<link>``.
SESSION_BRANCH_PREFIX = "ar"
#: A link name as a branch and folder component.
_LINK_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


#: The give-backs that count the submission (main's ruling Q2, module stage_retry): a stage that already
#: retried its passing infrastructure failure, or met one likely to recur.
COUNTED_RETURNS = frozenset({"infrastructure", "colead"})


class LandingReturned(RuntimeError):
    """The landing gave the change back to its session: ``reason`` ``conflict`` (the change does not
    apply onto the moved base), ``ci`` (the CI pipeline fails at the moved base), ``infrastructure``
    (the CI pipeline could not judge it there, a cause outside the change, its gate stage's retries
    spent or one likely to recur), ``colead`` (the co-lead could not review the changed patch: its
    review stage's retries spent or a failure likely to recur), ``review`` (the co-lead rejects the
    changed patch, or its re-review failed otherwise) or ``root`` (the root checkout is not clean on
    the authoring branch). Nothing landed; the session refunds the submission except for
    ``infrastructure`` and ``colead`` (:data:`COUNTED_RETURNS`, main's ruling Q2: the stage already
    retried it) and, with ``coder_text``, hands the coder its next turn. The message is what the holder
    reads."""

    def __init__(self, message: str, *, reason: str, coder_text: str = "", files: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.reason = reason
        self.coder_text = coder_text
        self.files = files


# ── names and places ─────────────────────────────────────────────────────────────────────────


def link_name(link: str) -> str:
    """``link`` as one branch and folder component (anything but letters, digits, ``.``, ``_``, ``-``
    becomes ``_``)."""
    name = _LINK_CHARS.sub("_", str(link)).strip("._") or "link"
    return name[:120]


def run_of(worktree_base: Path) -> str:
    """The run an authoring folder belongs to (``runs/<run>/authoring``), else ``local``."""
    base = Path(worktree_base)
    if base.name == "authoring" and base.parent.parent.name == "runs":
        return base.parent.name
    return "local"


def session_branch(run: str, link: str) -> str:
    """The branch a session's worktree is on: ``ar/<run>/<link>``."""
    return f"{SESSION_BRANCH_PREFIX}/{link_name(run)}/{link_name(link)}"


def link_folder(worktree_base: Path, toolkit: str, link: str) -> Path:
    """``<authoring>/<toolkit>/<link>/``: the session's tree (``tree/``), base ref, snapshots and the
    patches of its uncommitted work."""
    return Path(worktree_base) / link_name(toolkit) / link_name(link)


def lock_path(toolkit: str) -> Path:
    """``<DATA_DIR>/locks/toolkit-<name>.lock``: one per toolkit, every run on the data dir."""
    from auto_research.env import runtime_data_dir

    return runtime_data_dir() / "locks" / f"toolkit-{link_name(toolkit)}.lock"


# ── git ──────────────────────────────────────────────────────────────────────────────────────


def _git(cwd: Path, *args: str, stdin: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
    try:
        out = subprocess.run(["git", *args], cwd=str(cwd), input=stdin, capture_output=True,
                             timeout=_GIT_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        from auto_research.sandbox.gate import _clear_index_lock

        _clear_index_lock(Path(cwd))
        raise RuntimeError(f"git {' '.join(args[:3])} timed out after {_GIT_TIMEOUT_S}s in {cwd}") from exc
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: "
                           f"{out.stderr.decode(errors='replace').strip()[:600]}")
    return out


def _text(cwd: Path, *args: str) -> str:
    return _git(cwd, *args).stdout.decode(errors="surrogateescape").strip()


def branch_tip(root: Path, branch: str) -> str:
    """The commit ``branch`` names in ``root``'s repository."""
    return _text(root, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}")


def _branch_exists(root: Path, branch: str) -> bool:
    return _git(root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0


def _worktrees(root: Path) -> list[tuple[Path, str]]:
    """Every linked worktree of ``root``'s repository: ``(path, branch)`` (branch ``""`` if detached)."""
    found: list[tuple[Path, str]] = []
    path: Path | None = None
    branch = ""
    for line in _text(root, "worktree", "list", "--porcelain").splitlines() + [""]:
        if line.startswith("worktree "):
            path, branch = Path(line[len("worktree "):]), ""
        elif line.startswith("branch refs/heads/"):
            branch = line[len("branch refs/heads/"):]
        elif not line and path is not None:
            found.append((path, branch))
            path = None
    return found[1:]  # the first entry is the main checkout


def change_patch(worktree: Path, base: str) -> bytes:
    """The whole change in ``worktree`` against ``base`` (tracked edits, deletions, new files, a commit
    the coder slipped), as a binary patch with full blob ids, leaving the tree as it was."""
    _git(worktree, "add", "-A")
    try:
        return _git(worktree, "diff", "--cached", "--binary", "--full-index", base).stdout
    finally:
        _git(worktree, "reset", "-q", base)


def patch_id(diff: bytes) -> str:
    """``git patch-id --stable`` of ``diff``: the same for the same change whatever the line numbers,
    so a clean rebase keeps it; ``""`` for no change."""
    if not diff.strip():
        return ""
    with tempfile.TemporaryDirectory() as scratch:
        out = _git(Path(scratch), "patch-id", "--stable", stdin=diff).stdout.decode().split()
    return out[0] if out else ""


def open_session_tree(root: Path, tree: Path, branch: str, base: str) -> None:
    """``git worktree add -b <branch> <tree> <base>``, first removing what a close that could not
    finish left at that place or under that name."""
    remove_session_tree(root, tree, branch)
    tree.parent.mkdir(parents=True, exist_ok=True)
    _git(root, "worktree", "add", "-q", "-b", branch, str(tree), base)


def remove_session_tree(root: Path, tree: Path | None, branch: str) -> None:
    """Remove a session's worktree (``None``: none registered) and its branch (its own; never the
    authoring branch). Raises when git refuses."""
    from auto_research.sandbox.merge_flow import _restore_owner_access

    if tree is not None and os.path.lexists(tree):
        tree = Path(tree)
        _restore_owner_access(tree)  # a folder the coder made unlistable stops the removal
        if _git(root, "worktree", "remove", "--force", "--force", str(tree), check=False).returncode != 0:
            shutil.rmtree(tree, ignore_errors=True)
    _git(root, "worktree", "prune")
    if _branch_exists(root, branch):
        _git(root, "branch", "-D", branch)


# ── the landing lock ─────────────────────────────────────────────────────────────────────────


@asynccontextmanager
async def toolkit_lock(toolkit: str, *, poll_s: float = LOCK_POLL_S) -> AsyncIterator[Path]:
    """Hold ``toolkit``'s landing lock: an exclusive ``flock`` on :func:`lock_path`, polled without
    blocking so the event loop (and a ``/stop``) keeps running while another landing holds it. The
    kernel releases it when its holder exits, however it exits, so a killed run's lock never blocks
    (the file's content, the holder's pid, is for a human reading it)."""
    path = lock_path(toolkit)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(poll_s)
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        yield path
    finally:
        os.close(fd)  # closing the descriptor releases the lock


# ── re-applying a change onto a moved base ───────────────────────────────────────────────────


class Rebased(NamedTuple):
    """What :func:`rebase_change` did: the paths holding conflict markers, the hunks git could not
    apply at all (each left as ``<path>.rej`` beside its file, or the path when it has none), and the
    saved patch of the whole change (``None`` when there was no change)."""

    conflicts: list[str]
    rejected: list[str]
    patch: Path | None

    @property
    def clean(self) -> bool:
        return not self.conflicts and not self.rejected


def rebase_change(worktree: Path, base: str, head: str, *, save_to: Path) -> Rebased:
    """Move the session's tree from ``base`` to ``head`` carrying its change: the change saved first as
    a patch at ``save_to`` (outside the tree), the tree (and its branch) reset to ``head``, the patch
    applied with ``--3way``, the result left unstaged. A file whose change conflicts holds the conflict
    marked. A patch git refuses whole (a file the new base deleted or that the change deletes and the
    base changed, a binary both changed) is applied again with ``--reject``: every hunk that applies
    lands, each refused one is kept as ``<path>.rej``; the saved patch keeps the whole change either
    way."""
    diff = change_patch(worktree, base)
    patch: Path | None = None
    if diff.strip():
        save_to.parent.mkdir(parents=True, exist_ok=True)
        save_to.write_bytes(diff)
        patch = save_to
    _git(worktree, "reset", "-q", "--hard", head)
    _git(worktree, "clean", "-ffdq")
    if patch is None:
        return Rebased([], [], None)
    applied = _git(worktree, "apply", "--3way", "--whitespace=nowarn", str(patch), check=False)
    conflicted = [p for p in _text(worktree, "diff", "--name-only", "--diff-filter=U").splitlines() if p]
    _git(worktree, "reset", "-q")  # unstaged: the gate reads the work tree, the coder cannot stage
    if applied.returncode == 0 or conflicted:
        return Rebased(conflicted, [], patch)
    # Refused whole (git apply is atomic: nothing landed). Hunk by hunk instead, the refused kept.
    _git(worktree, "reset", "-q", "--hard", head)
    _git(worktree, "clean", "-ffdq")
    again = _git(worktree, "apply", "--reject", "--whitespace=nowarn", str(patch), check=False)
    message = again.stderr.decode(errors="replace") + applied.stderr.decode(errors="replace")
    named = set(re.findall(r"error: (?:patch failed: )?([^:\s]+)(?::\d+)?: ", message))
    rejected = sorted({str(p.relative_to(worktree)) for p in Path(worktree).rglob("*.rej")} | named)
    return Rebased([], rejected or ["<the change>"], patch)


# ── the root checkout ────────────────────────────────────────────────────────────────────────


def root_problem(root: Path, branch: str) -> str | None:
    """Why ``root`` cannot be fast-forwarded now (not on ``branch``, or not clean), else ``None``."""
    from auto_research.sandbox.merge_flow import _current_branch, _dirty_paths

    current = _current_branch(root)
    if current != branch:
        return f"the toolkit checkout {root} is on {current!r}, not the authoring branch {branch!r}"
    dirty = _dirty_paths(root)
    if dirty:
        return f"the toolkit checkout {root} has changes nobody committed: {dirty[:5]}"
    return None


def fast_forward(root: Path, sha: str) -> None:
    """Move the root checkout's branch to ``sha`` by ``merge --ff-only`` (nothing else moves it)."""
    _git(root, "-c", "core.hooksPath=/dev/null", "merge", "--ff-only", "-q", sha)


# ── trailers ─────────────────────────────────────────────────────────────────────────────────


def verdict_sha256(verdict: Any) -> str:
    """The SHA-256 of a co-lead verdict as filed (its JSON)."""
    dump = verdict.model_dump_json() if hasattr(verdict, "model_dump_json") else repr(verdict)
    return hashlib.sha256(dump.encode()).hexdigest()


def landing_trailers(session: Any) -> dict[str, str]:
    """The git trailers of a landed commit (CrossAudit's receipt binding, read by the human in
    ``git log``): run and link, the brief and the version reviewed, the CI pipeline's report hash, the
    toolkit's declared CI (``none`` until a toolkit declares one), the co-lead's member and its
    verdict's hash, the change's patch id."""
    brief = getattr(session, "brief", None)
    gate = getattr(session, "last_gate", None)
    review = getattr(session, "last_review", None)
    trailers = {
        "AR-Run": getattr(session, "run_id", "") or "local",
        "AR-Link": getattr(session, "link", "") or "",
        "AR-Tool": session.tool_spec.proposed_tool_name,
        "AR-Brief": getattr(brief, "id", None) or session.tool_spec.id,
        "AR-Brief-Version": getattr(session, "reviewed_spec_sha", None) or "unbound",
        "AR-Gate-Report": getattr(gate, "report_hash", "") or "none",
        "AR-CI-Declared": getattr(session, "declared_ci_sha256", None) or "none",
        "AR-Colead": getattr(session, "reviewed_by", None) or "unnamed",
        "AR-Verdict": verdict_sha256(review) if review is not None else "none",
        "AR-Patch-Id": getattr(session, "reviewed_patch_id", None) or "none",
    }
    return {k: " ".join(str(v).split()) for k, v in trailers.items() if str(v).strip()}


# ── landing ──────────────────────────────────────────────────────────────────────────────────

#: The ledger lines of a landing (row K8 reads them at a resume): the change entered the queue
#: accepted; the commit about to be fast-forwarded; the fast-forward done.
QUEUE_EVENT = "pipeline.land.queue"
#: A landing that ended without landing and without giving the change back to its coder (a refused
#: fast-forward or commit, a fault): the change is no longer in the queue (row K8, main's ruling 8).
FAILED_EVENT = "pipeline.land.failed"
INTENT_EVENT = "pipeline.land.intent"
LAND_EVENT = "pipeline.land"


def manifest_sha256(manifest: Mapping[str, str] | None) -> str | None:
    """The SHA-256 of a changeset manifest (``{path: identity}``) as sorted JSON; ``None`` for none."""
    if manifest is None:
        return None
    import json

    return hashlib.sha256(json.dumps(dict(manifest), sort_keys=True).encode()).hexdigest()


def queued_acceptance(session: Any) -> dict[str, Any]:
    """What a change entering the queue was accepted on (row K8): the co-lead's verdict as filed, its
    member, the patch id and the manifest hash it is bound to, and the brief version it reviewed."""
    review = getattr(session, "last_review", None)
    return {
        "verdict": review.model_dump(mode="json") if hasattr(review, "model_dump") else None,
        "member": getattr(session, "reviewed_by", None),
        "patch_id": getattr(session, "reviewed_patch_id", None),
        "manifest_sha256": manifest_sha256(getattr(session, "_reviewed_manifest", None)),
        "brief_sha256": getattr(session, "reviewed_spec_sha", None),
    }


def on_branch(root: Path, branch: str, sha: str) -> bool:
    """Whether ``branch`` of ``root``'s repository holds commit ``sha`` (row K8: a landing cut between
    its intent line and its record is adopted only then)."""
    try:
        tip = branch_tip(root, branch)
    except RuntimeError:
        return False
    return _git(root, "merge-base", "--is-ancestor", sha, tip, check=False).returncode == 0


def landed_by_trailers(root: Path, branch: str, *, run: str, link: str, since: str | None = None) -> str | None:
    """The commit on ``branch`` (after ``since``, when given) whose ``AR-Run`` and ``AR-Link`` trailers
    name ``run`` and ``link``: a landing whose intent line was lost (main's K8 ruling 12), or ``None``."""
    try:
        tip = branch_tip(root, branch)
    except RuntimeError:
        return None
    span = f"{since}..{tip}" if since else tip
    out = _git(root, "log", "--format=%H%x00%B%x01", span, check=False)
    if out.returncode != 0:
        return None
    for entry in out.stdout.decode(errors="replace").split("\x01"):
        sha, _, body = entry.strip().partition("\x00")
        trailers = dict(re.findall(r"^(AR-[A-Za-z-]+):\s*(.*)$", body, flags=re.M))
        if sha and trailers.get("AR-Run", "").strip() == run and trailers.get("AR-Link", "").strip() == link:
            return sha.strip()
    return None


def commit_manifest(root: Path, sha: str) -> dict[str, str]:
    """The files commit ``sha`` changed against its parent, each ``deleted`` or ``changed``: read from
    the commit itself (an adopted landing's environments are built from it, row K8)."""
    out = _text(root, "diff-tree", "--no-commit-id", "--name-status", "-r", "--root", sha)
    manifest: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        if parts[0].startswith("R") and len(parts) == 3:  # a rename: its old path is gone
            manifest[parts[1]] = "deleted"
        manifest[parts[-1]] = "deleted" if parts[0].startswith("D") else "changed"
    return manifest



async def land(session: Any, message: str) -> str:
    """Land ``session``'s accepted change on its target's authoring branch through the queue; return
    the landed SHA. Raises :class:`LandingReturned` when the change goes back to its session, and
    ``RuntimeError`` when the commit or the fast-forward fails (the tree then holds the change again).
    """
    target, root, branch = session.target, Path(session._toolkit_root), session.branch
    monitor = session._monitor
    tags = {"toolkit": target.name, "link": session.link}
    try:
        return await _land(session, message, target, root, branch, monitor, tags)
    except LandingReturned:
        raise  # given back to its coder: the session records it (``pipeline.land.returned``)
    except Exception as exc:
        # Every other exit lands nothing: the change has left the queue (row K8, main's ruling 8). A stop
        # (a cancel) writes nothing: the change is still queued when the run resumes.
        await emit(monitor, FAILED_EVENT, level=3, summary=f"{session.link}: the landing on {target.name} failed",
                   data={**tags, "error": f"{type(exc).__name__}: {exc}"[:600]})
        raise


async def _land(session: Any, message: str, target: Any, root: Path, branch: str, monitor: Any,
                tags: dict[str, Any]) -> str:
    """:func:`land`'s body."""
    # The change enters the queue accepted (row K8): what it was accepted on, so a resume finding the
    # link here lands it again on the same verdict, for the identical changeset only.
    await emit(monitor, QUEUE_EVENT, level=5, summary=f"{session.link}: queued to land on {target.name}",
               data={**tags, **queued_acceptance(session)})
    async with toolkit_lock(target.name):
        problem = await asyncio.to_thread(root_problem, root, branch)
        if problem is not None:
            raise LandingReturned(f"{problem}; nothing landed. A human sets the checkout right, then "
                                  "submit again.", reason="root")
        head = await asyncio.to_thread(branch_tip, root, branch)
        base = session._base_ref
        if head != base:
            saved = Path(session._link_dir) / f"landing_{head[:10]}.patch"
            moved = await asyncio.to_thread(rebase_change, session.worktree, base, head, save_to=saved)
            session.moved_to(head)
            await emit(monitor, "pipeline.land.rebased", level=4,
                       summary=f"{session.link}: {target.name} moved {base[:10]} → {head[:10]}"
                               + ("; re-applied cleanly" if moved.clean else
                                  f"; {len(moved.conflicts) + len(moved.rejected)} file(s) to resolve"),
                       data={**tags, "from": base, "to": head, "conflicts": moved.conflicts,
                             "rejected": moved.rejected, "patch": str(moved.patch) if moved.patch else None})
            if not moved.clean:
                files = [*moved.conflicts, *moved.rejected]
                parts = []
                if moved.conflicts:
                    parts.append(f"these files hold conflict markers: {', '.join(moved.conflicts[:20])}")
                if moved.rejected:
                    parts.append("these parts of your change could not be applied and are kept as "
                                 "rejected hunks (a .rej file beside its file, where git could write one): "
                                 f"{', '.join(moved.rejected[:20])}")
                raise LandingReturned(
                    f"the authoring branch of {target.name} moved to {head[:10]} while this change waited to "
                    f"land, and the change does not apply onto it cleanly ({', '.join(files[:10])}). The "
                    f"working tree now sits on {head[:10]}, the whole change saved at {moved.patch}, and "
                    "the coder has its next turn to bring it onto the new base. This submission is not "
                    "counted; submit again once the coder is done",
                    reason="conflict", files=tuple(files),
                    coder_text=(
                        f"The authoring branch moved to {head[:10]} while your change waited to land. Your "
                        "working tree now sits on that commit with your change re-applied where it applied; "
                        + "; ".join(parts) + ". Your whole change, as you submitted it, is saved at "
                        f"{moved.patch}. Bring every part of it onto the new base so both the new base's code "
                        "and your tool work, delete any .rej file once its hunk is applied, re-run pytest "
                        "until green, then stop."),
                )
            gate = await session.gate_stage()  # a passing infrastructure failure is run again in place
            if not gate.passed and gate.infrastructure:
                from auto_research.sandbox.merge_flow import infrastructure_cause

                raise LandingReturned(
                    f"the authoring branch of {target.name} moved to {head[:10]}; the change re-applied "
                    "cleanly, and the CI pipeline could not judge it there for a cause outside the change "
                    f"({infrastructure_cause(gate) or gate.reason or 'its infrastructure'}"
                    + ("; likely to recur until a human acts" if gate.infrastructure == "recurring"
                       else ", on every attempt") + "). Nothing landed; this submission counts against your "
                    "budget. Say so in your report if it recurs", reason="infrastructure")
            if not gate.passed:
                from auto_research.sandbox.merge_flow import _gate_feedback_message

                raise LandingReturned(
                    f"the authoring branch of {target.name} moved to {head[:10]}; the change re-applied "
                    f"cleanly but the CI pipeline fails on the new base ({gate.reason or 'see the coder'}). "
                    "The coder has its next turn to fix it. This submission is not counted; submit again "
                    "once the coder is done", reason="ci", coder_text=_gate_feedback_message(gate),
                )
            changed = await asyncio.to_thread(session.current_patch_id)
            if changed != session.reviewed_patch_id:
                try:
                    review = await session.review_stage(gate)  # a passing co-lead failure restarts the review
                except Exception as exc:  # noqa: BLE001 — an account-wide failure is raised as it is
                    if getattr(exc, "account_wide", False):
                        raise
                    from auto_research.sandbox.review import review_failure

                    session.last_review = None  # the approval was of the change at the old base
                    failure = review_failure(exc)
                    if failure is not None:
                        raise LandingReturned(
                            f"the change re-applied onto {head[:10]} differs from the one the co-lead approved, "
                            f"and the co-lead review {failure.what}"
                            + (", on every attempt" if failure.passing else ", likely to recur")
                            + ". Nothing landed; this submission counts against your budget. Say so in your "
                            "report if it recurs", reason="colead") from exc
                    raise LandingReturned(
                        f"the change re-applied onto {head[:10]} differs from the one the co-lead approved, "
                        f"and the co-lead could not review it again ({type(exc).__name__}: "
                        f"{str(exc)[:200]}). This submission is not counted; submit again",
                        reason="review") from exc
                if not review.approved:
                    from auto_research.sandbox.merge_flow import _review_feedback_message

                    raise LandingReturned(
                        f"the change re-applied onto {head[:10]} differs from the one the co-lead approved, "
                        "and the co-lead rejected it: " + ("; ".join(review.issues) or review.rationale)
                        + ". The coder has its next turn to address it. This submission is not counted",
                        reason="review", coder_text=_review_feedback_message(review))
            else:
                session.carry_review(gate)
                await emit(monitor, "review.carried", level=5,
                           summary=f"{session.link}: the rebased change has the reviewed patch id; the "
                                   "co-lead's verdict stands",
                           data={**tags, "patch_id": changed})
        sha = await session.commit_on_branch(message, trailers=landing_trailers(session))
        await emit(monitor, INTENT_EVENT, level=4,
                   summary=f"{session.link}: landing {sha[:10]} on {target.name}",
                   data={**tags, "sha": sha})
        # Git moves the branch in a thread a cancel cannot stop: a cancel here (a parent's stop of the
        # holder, the run's /stop) waits for it under the lock and records where the branch ended, so
        # whoever reconciles next (``units.pipeline.Chain``'s stop arm, a resume) reads a settled branch.
        moving = asyncio.ensure_future(asyncio.to_thread(fast_forward, root, sha))
        try:
            await asyncio.shield(moving)
        except asyncio.CancelledError:
            await asyncio.wait({moving})
            if moving.exception() is None:
                await emit(monitor, LAND_EVENT, level=3,
                           summary=f"{session.link}: {target.name} fast-forwarded to {sha[:10]}",
                           data={**tags, "sha": sha, "base": head})
            # A refused one leaves the commit on the session's own branch: the session's close saves it
            # as a patch against its base and removes the branch.
            raise
        except Exception as exc:
            await asyncio.to_thread(session.uncommit)
            raise RuntimeError(f"the toolkit checkout could not fast-forward to {sha[:10]}: {exc}") from exc
        await emit(monitor, LAND_EVENT, level=3,
                   summary=f"{session.link}: {target.name} fast-forwarded to {sha[:10]}",
                   data={**tags, "sha": sha, "base": head})
    return sha


# ── sessions whose run is dead ───────────────────────────────────────────────────────────────


class Pruned(NamedTuple):
    """One session removed by :func:`prune_dead_sessions`: its branch, worktree and saved patch."""

    branch: str
    tree: str | None
    patch: str | None


def prune_dead_sessions(root: Path, is_dead: Callable[[str], bool]) -> list[Pruned]:
    """Remove every session worktree and branch (``ar/<run>/<link>``) of ``root``'s repository whose
    run ``is_dead``: a tree holding uncommitted work has it saved first as a patch in its link folder
    (``pruned_<link>_<n>.patch``). Its link folder (snapshots, earlier patches) is kept. Returns what
    was removed; a session whose run is alive or unknown is left alone."""
    root = Path(root)
    removed: list[Pruned] = []
    if not (root / ".git").exists():
        return removed  # no repository: no session ever opened on it
    trees = {branch: path for path, branch in _worktrees(root) if branch}
    refs = _text(root, "for-each-ref", "--format=%(refname:short)", f"refs/heads/{SESSION_BRANCH_PREFIX}/")
    for branch in [b for b in refs.splitlines() if b.strip()]:
        parts = branch.split("/")
        if len(parts) < 3 or not is_dead(parts[1]):
            continue
        tree = trees.get(branch)
        patch: str | None = None
        if tree is not None and tree.is_dir():
            try:
                # Against where the session branch left the authoring line: a commit nobody landed
                # on it is carried into the patch with the uncommitted work.
                base = _text(root, "merge-base", branch_tip(root, branch), "HEAD")
                diff = change_patch(tree, base)
                if diff.strip():
                    folder = tree.parent
                    path = folder / f"pruned_{link_name(parts[-1])}_{len(list(folder.glob('pruned_*.patch'))) + 1}.patch"
                    path.write_bytes(diff)
                    patch = str(path)
            except Exception:  # noqa: BLE001 — a patch is an economy; the removal goes on
                patch = None
        remove_session_tree(root, tree, branch)
        removed.append(Pruned(branch, str(tree) if tree is not None else None, patch))
    return removed


def trailers_of(root: Path, sha: str) -> Mapping[str, str]:
    """The ``AR-*`` trailers of commit ``sha`` (for a reader and the tests)."""
    body = _text(root, "log", "-1", "--format=%B", sha)
    return {k: v.strip() for k, v in re.findall(r"^(AR-[A-Za-z-]+):\s*(.*)$", body, flags=re.M)}

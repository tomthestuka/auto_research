"""Tool-authoring harness — Phase 2 step 2 (CLAUDE.md §9.3/§9.4/§9.9).

``propose_and_pr`` spawns a Sonnet coding sub-agent (the Claude Agent SDK) that writes
both toolkit halves (``lib/`` human-half + ``skills/TOOL_MANIFEST`` ai-half) and tests in
an **isolated git worktree** on ``research_toolkit``, then drives the bounded rework loop:

    L0  author self-correction (inside the SDK session, ``max_turns``)
    L1  escalation when blocked — web search · message(to=lead|human) (an independent path
        to the human, so the lead is never the sole oracle)
    L2  deterministic gate rejection → re-drive the warm session (``gate_rework_cap``)
    L3  provider-decorrelated co-lead review rejection → re-drive (``review_rework_cap``)
    L4  cap exhausted → no commit; return failed/needs_human so the lead raises to the
        human for instructions (§9.6/§9.7) — never fabricate.

The orchestration is **code, never the LLM**. The deterministic gate is real as of step 3
(``gate.run_gate``, the default ``run_gate`` hook); the provider-decorrelated co-lead review
is real as of step 4 (``review.make_review_hook``, the default ``run_review`` hook). All
hooks remain injectable so the loop is exercised deterministically in tests. ``approve_edit``
— the only place git commits — is real as of step 6: on gate-pass ∧ review-pass it stages
**exactly** the files the gate verified (``gate.collect_targets``, explicit-path, never
``git add -A``) and lands one atomic commit on the working branch, whose subject is the
co-lead's ``commit_summary``. The runtime never touches master; a human merges out of band.
"""

from __future__ import annotations

import asyncio
import difflib
import inspect
import json
import logging
import os
import subprocess
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import contextmanager, suppress
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, NamedTuple, NoReturn


from auto_research.config_paths import load_yaml, orchestration_yaml
from auto_research.agents.prompts import load_prompt
from auto_research.hitl import HumanHandler, HumanInputRequired, resolve_human
from auto_research.models.types import RoleModelConfig
from auto_research.sandbox.coder.backend import (
    CodingPipeline,
    PipelineLaunch,
    PipelineServices,
    PipelineStartFailed,
)
# The coding pipelines are reached through the contract (``_build_backend``). Three of the Claude
# instance's helpers are still read here: ``_default_sdk_client_factory`` is the default client seam
# ``build_authoring_session`` hands every session (the one tests script the coder through), and two
# are imported from here by callers.
from auto_research.sandbox.coder.claude_sdk import (  # noqa: F401 — re-exported
    _default_sdk_client_factory,
    _drive_author,
    _with_live_anthropic_key,
)
from auto_research.sandbox.coder.events import cap_text, emit
from auto_research.sandbox.gate import _clear_index_lock
from auto_research.schemas import GateReport, HumanQuery, MergeFlowResult, ToolReviewVerdict, ToolSpec
from auto_research.toolkit_contract import ToolkitContract

# Type aliases for the injectable hooks (stubs in step 2; real impls in steps 3/4).
GateHook = Callable[[Path, ToolSpec], Awaitable[GateReport]]
ReviewHook = Callable[[Path, ToolSpec, GateReport], Awaitable[ToolReviewVerdict]]
#: The ledger line a submission's gate or review stage writes before it runs again (``AuthoringSession._stage``).
STAGE_RETRY_EVENT = "pipeline.stage.retry"

# ``HumanInputRequired`` and ``HumanHandler`` are the §9.8 raise-to-human types — now owned
# by ``auto_research.hitl`` and re-exported here for back-compat (the author's ask_human
# path used them first; ``tests/test_merge_flow.py`` imports the name from here).


# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------


@lru_cache(maxsize=4)
def _load_orchestration(path: Path) -> dict:
    try:
        with path.open("r", encoding="utf-8") as f:
            return load_yaml(f) or {}
    except OSError:
        return {}


def _orchestration_config() -> dict:
    """Load and cache the configured ``orchestration.yaml`` (best-effort).

    Cached **on the resolved path** rather than on nothing: an override is a per-process decision
    set before the process starts, so in a real run the key never changes, but keying on it means a
    test that points the process elsewhere is not served the previous directory's answer.
    """
    return _load_orchestration(orchestration_yaml())


def _cap(key: str, default: int) -> int:
    return int(_orchestration_config().get(key, default))


def stage_retries() -> tuple[int, float]:
    """``tool_author_stage_retries`` (``orchestration.yaml``), read at the call: how many times a coding
    link's gate or review stage runs again on a passing infrastructure failure, and the wait before the
    first retry in seconds (doubling for each further one). Defaults 2 and 10."""
    setting = _orchestration_config().get("tool_author_stage_retries") or {}
    return int(setting.get("retries", 2)), float(setting.get("wait_s", 10))


def infrastructure_cause(gate: GateReport) -> str:
    """What kept the CI pipeline from judging the change (``GateReport.infrastructure``): the details of
    its failing ``infrastructure.*`` checks."""
    return "; ".join(c.detail for c in gate.layer_b if c.name.startswith("infrastructure.") and not c.passed)


def _resolve_toolkit_root() -> Path:
    """The toolkit checkout a check run by hand looks at when given no root (the unbound default,
    ``toolkit_contract.pipeline_toolkit``); a run passes each toolkit's root explicitly."""
    from auto_research.toolkit_contract import pipeline_toolkit

    return pipeline_toolkit().root


def check_toolkit_git_identity(root: Path | None = None) -> None:
    """Launch-time preflight (no LLM): assert ``research_toolkit`` has a git commit identity.

    ``approve_edit`` relies on the **ambient** git identity (CLAUDE.md §9.9). If ``user.name``
    or ``user.email`` is unset there, the runtime's atomic commit would fail mid-flow — so we
    fail loudly at launch with a precise remediation instead. Registered in
    ``auto_research.preflight``.
    """
    root = Path(root) if root is not None else _resolve_toolkit_root()
    if not (root / ".git").exists() and not root.is_dir():
        raise RuntimeError(
            f"toolkit root {root!r} (config/orchestration.yaml `toolkits:`) is not a git checkout; "
            "the runtime cannot commit authored tools there."
        )
    missing = [
        key
        for key in ("user.name", "user.email")
        if not subprocess.run(
            ["git", "-C", str(root), "config", "--get", key],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT_S,
        ).stdout.strip()
    ]
    if missing:
        raise RuntimeError(
            f"The toolkit ({root}) has no git commit identity ({', '.join(missing)} unset). "
            f"Set it so runtime tool commits don't fail, e.g.:\n"
            f"  git -C {root} config user.name 'auto_research'\n"
            f"  git -C {root} config user.email 'auto-research@localhost'"
        )


def _resolve_tool_author_branch() -> str:
    """The authoring branch a check run by hand looks at when given none (the unbound default's
    ``authoring_branch``, ``toolkit_contract.pipeline_toolkit``); a run passes each toolkit's branch."""
    from auto_research.toolkit_contract import pipeline_toolkit

    return pipeline_toolkit().authoring_branch


def _current_branch(root: Path) -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT_S,
        ).stdout.strip()
    except subprocess.TimeoutExpired:
        return ""  # unknown: never the authoring branch


def _dirty_paths(root: Path) -> list[str]:
    """The paths making ``root`` dirty, or empty when it is clean.

    Named rather than counted (N4): the unclean-branch error used to print remediation commands
    and no paths, so slot 5's dirtying file (2026-09-08) is **permanently undetermined** — the
    trial's clone was swept at teardown and the only record said "has uncommitted changes".

    ``-uall`` for the same reason: plain ``--porcelain`` collapses a new directory to its own
    name, so an untracked file inside one would still not be identified (this is why
    ``gate.collect_all_changes`` uses it too).
    """
    _restore_owner_access(root)  # a FIFO or a nested-repository trap would hang the status
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "-uall"],
            capture_output=True, text=True, errors="surrogateescape", timeout=_GIT_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        _clear_index_lock(root)
        return ["<git status timed out>"]
    if proc.returncode != 0:  # a status git could not produce is never a clean tree
        return [f"<git status failed: {proc.stderr.strip()[:200]}>"]
    return [line[3:].strip() for line in proc.stdout.splitlines() if line.strip()]


def _is_dirty(root: Path) -> bool:
    return bool(_dirty_paths(root))


class ToolkitBranchUnclean(RuntimeError):
    """The authoring branch has uncommitted changes when a clean, committable tree was required.

    A ``RuntimeError`` subclass so the launch preflight still aggregates it normally, but a
    distinct type so the **mid-run** authoring path can catch it specifically and degrade to an
    honest §9.6 terminal instead of crashing the run (a generic ``except RuntimeError`` would
    mask real bugs). Since row K2 no coder edits the root checkout and the runtime moves it only by
    the queue's fast-forward, so a dirty root is a person's edit: the launch refuses it, and so does
    a resume (row K8, ``graph.runtime``), leaving the edit for that person.
    """


def check_toolkit_branch_clean(root: Path | None = None, branch: str | None = None) -> None:
    """Launch-time preflight (no LLM): assert ``research_toolkit`` is on the authoring branch
    and has a clean working tree (CLAUDE.md §9.9, step 7).

    Direct-branch authoring commits straight onto ``branch`` (the contract's ``authoring_branch``)
    in the toolkit root. A wrong branch would commit authored tools to the wrong place. A dirty
    tree **at launch** means a prior run was interrupted before its in-run auto-reset could run
    (``propose_and_pr`` resets a non-committed attempt back to HEAD — §9.9) or a human left
    edits; either way the human inspects/cleans before the next run, lest unrelated changes get
    swept into the next atomic commit. Tolerant when ``root`` isn't a git checkout (mirrors
    :func:`check_toolkit_git_identity`) so it only bites a real configured run. Prints precise
    remediation so the aggregated preflight error is actionable.
    """
    root = Path(root) if root is not None else _resolve_toolkit_root()
    branch = branch or _resolve_tool_author_branch()
    if not (root / ".git").exists():
        return  # not a git checkout — check_toolkit_git_identity already reports this
    current = _current_branch(root)
    if current != branch:
        raise RuntimeError(
            f"The toolkit ({root}) is on branch {current!r}, not the authoring branch "
            f"{branch!r}. Switch before running, e.g.:\n  git -C {root} checkout {branch}"
        )
    if _is_dirty(root):
        raise ToolkitBranchUnclean(
            f"The toolkit ({root}) has uncommitted changes on {branch!r}. A prior tool "
            f"authoring may have failed terminally and left edits for you to inspect (§9.9).\n"
            f"Uncommitted paths:\n" + "".join(f"  {p}\n" for p in _dirty_paths(root))
            + f"Commit or remove them on the checkout, then start (or resume) the run:\n"
            f"  git -C {root} status\n"
            f"  git -C {root} restore . && git -C {root} clean -fd   # discard, if appropriate"
        )


def _resolve_coder_model() -> str:
    """The model id of the configured ``coder`` member (no hardcoded id, §6).

    A convenience over :func:`~auto_research.sandbox.coder.harness.coder_member` for callers that
    want only the id. The authoring flow itself carries the whole member, so the model, the
    provider that decides review routing, and the harness that spawns the author can never come
    from three separate config reads that disagree.
    """
    from auto_research.sandbox.coder.harness import coder_member

    return coder_member().model


# ----------------------------------------------------------------------------
# Structure context — runtime-safe only (real toolkit source + config), never DOCS.md
# ----------------------------------------------------------------------------


def _build_structure_context(workdir: Path, target: ToolkitContract) -> str:
    """Assemble the local-structure context the author is seeded with.

    Runtime-safe sources only (CLAUDE.md §4): the layout of the toolkit contract's
    ``template_package`` + its top-level source, the data sets the CI pipeline provides and the
    environments. Never reads any ``DOCS.md``/``CLAUDE.md``.

    ``workdir`` is the author's actual working directory (its cwd) — the ``research_toolkit``
    checkout it edits (``toolkit_root`` itself in direct-branch mode, the worktree otherwise).
    Its absolute path is stated up front and every template path is printed **absolute**, so
    the author never has to guess the toolkit root: it used to receive relative paths with no
    root stated and burned turns probing wrong roots (``/root/…`` → EACCES → ``find /``). A tool
    reaches stored data through ``record`` arguments, never a store's location, so no store path
    is listed. ``target``: the toolkit the session authors into (its name, template package and
    environments).
    """
    workdir = Path(workdir)
    contract = target
    parts: list[str] = [
        f"# Working directory (your cwd): {workdir}\n"
        f"This absolute path is the {contract.name} checkout you edit; every tool package "
        "lives directly under it, and the paths below are absolute — use them verbatim."
    ]
    name = contract.template_package
    template = workdir / name
    if template.is_dir():  # present at launch (``check_toolkit_contract``)
        tree = sorted(
            str(p)
            for p in template.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )
        parts.append(f"# Template package layout (mirror {name} exactly):\n" + "\n".join(tree))
        for rel in (f"{name}/__init__.py", f"{name}/skills/__init__.py"):
            src = workdir / rel
            if src.is_file():
                parts.append(f"# {src}\n```python\n{src.read_text(encoding='utf-8')}\n```")

    data_sets = _data_set_context(contract)
    if data_sets:
        parts.append(data_sets)
    environments = _environment_context(workdir, contract)
    if environments:
        parts.append(environments)
    return "\n\n".join(parts)


def _data_set_context(target: ToolkitContract | None = None) -> str:
    """The data sets the CI pipeline provides to a ``data("<name>")`` test of the toolkit ``target``
    (the launch's pins of its ``ci.yaml`` data sets: ``gate._gate_data``), and how a test reads each
    one. Empty when the run pinned none."""
    from auto_research.sandbox.gate import _gate_data

    try:
        provided = _gate_data(target)
    except Exception:  # noqa: BLE001 — names for the seed only; no single toolkit leaves them out
        return ""
    if not provided:
        return ""
    lines = "\n".join(f"- `{name}`: a test marked `data(\"{name}\")` takes the `seed` fixture and asks "
                       f"`seed(data=\"{name}\")` for its whole product, or `seed(data=\"{name}\", paths=[...])` "
                       "for some of its files, and reads them by record through storelib" for name in sorted(provided))
    return ("# Data sets the CI pipeline provides (products of the run's store, seeded into its test run's "
            "throwaway store on request; your own shell has no such store, so a data test skips there with its "
            "reason and runs in run_ci):\n" + lines)


def _environment_context(workdir: Path, target: ToolkitContract) -> str:
    """The environments a coder can name or layer on (env plan B3c-3): each package's ``env:``, the
    definitions under ``envs/``, the default one (where a package naming none runs), the human
    environments a definition may name as ``base``, the declared externals and the environment
    names other declared toolkits hold. Names only, from the tree, the toolkit contract (``target``,
    the session's toolkit) and config."""
    from auto_research.sandbox.gate import _package_env

    named = {
        package: env for package in target.packages(workdir) if (env := _package_env(workdir / package))
    }
    definitions = sorted(p.name for p in (workdir / "envs").glob("*") if p.is_dir()) \
        if (workdir / "envs").is_dir() else []
    try:
        from auto_research.env import declared_externals, human_environments
        from auto_research.toolkit_contract import environment_names, toolkits

        humans = sorted(human_environments())
        externals = sorted(declared_externals())
        default = target.default_env
        # Names another declared toolkit holds: `ar-<name>` is one prefix for every toolkit.
        taken = sorted({name for c in toolkits() if c.name != target.name for name in environment_names(c)})
    except Exception:  # noqa: BLE001 — names for the seed only; a config gap leaves them out
        humans, externals, default, taken = [], [], None, []
    lines = [f"- package {pkg}: env `{env}`" for pkg, env in named.items()]
    lines.append(f"- definitions under envs/: {', '.join(definitions) or 'none yet'}")
    if default:
        lines.append(f"- a package naming no env runs in `{default}` (envs/{default}/)")
    if humans:
        lines.append(f"- human environments a definition may use as `base`: {', '.join(humans)}")
    if externals:
        lines.append(f"- declared externals: {', '.join(externals)}")
    if taken:
        lines.append(f"- names other toolkits' environments hold (give a new one another name): {', '.join(taken)}")
    return "# Software environments (see your system prompt's environment section):\n" + "\n".join(lines)


# ----------------------------------------------------------------------------
# Monitor emit helpers — make the authoring flow (coder stream, escalations, gate/
# review/commit) legible in the run's JSONL. Defined in ``coder.events`` so an author
# harness records under the same names without importing the flow that drives it.
# ----------------------------------------------------------------------------

_cap_text = cap_text
_emit = emit


# ----------------------------------------------------------------------------
# Escalation handlers (L1) — directly unit-testable, wrapped as MCP tools below
# ----------------------------------------------------------------------------


def _make_ask_lead_handler(
    session_ref: Callable[[], Any], *, lead: Any | None = None, monitor: Any | None = None
) -> Callable[..., Awaitable[str]]:
    """The coder's ``message(to="lead")``: post the text to the lead's inbox and return at once.

    **Non-blocking by design.** It used to call ``lead.clarify_for_author``, which opened a
    SECOND ReAct conversation on the lead — running concurrently with the lead's own turn, on the
    same shared tool provider, with none of the context of the brief it was answering about.
    Measured live 2026-09-12: 100 clarification tool calls interleaved with 76 cycle tool calls,
    an answer 326 s later, and a coder that had timed out and moved on.

    Now nobody waits on anybody. The text lands in the lead's inbox (E12) — the same queue every
    text a seat receives travels, drained at the lead's next safe boundary — and wakes a lead
    parked in ``wait_for_reply``. The session marks the question open, so the lead's
    ``drive_coder`` answer steers the turn the coder is still running.
    """

    async def handler(message: str, *, kind: str = "clarify_code") -> str:
        session = session_ref()
        if session is None or lead is None:
            return "The lead is not reachable from this session."
        control = lead.ensure_run_control()
        key = lead.agent_key
        if getattr(session, "_steer_event", None) is None and hasattr(session, "watch_steers"):
            session.watch_steers(control.steer_event(key))
        control.add_steer(key, message, sender="coder", kind="message")
        session.mark_question_open()
        await _emit(
            monitor, "coder.ask_lead", level=4,
            summary=f"coder asked the lead: {_cap_text(message, 80)}",
            data={"kind": kind, "message": message},
        )
        return "delivered. The lead reads it at its next step; its answer reaches you in your turn."

    return handler


# What the author is told when it raises to a human on an unattended run. Reached as a tool
# ERROR, never as an answer: `resolve_human` raising is what MCP turns into an `isError` result,
# so nothing a human did not say is ever recorded as a human reply (no `.answer` event fires).
# Deliberately domain-neutral — the toolkit is not tied to one field, so this names channels
# rather than kinds of document (cf. CLAUDE.md §4 on runtime prompts).
UNATTENDED_GUIDANCE = (
    "No attending human on this run — this question reaches nobody, so ground the decision "
    "yourself and keep going.\n"
    "1. SEARCH THE WEB FIRST, and search it hard: this is the strongest resource you have here. "
    "Look for how others have solved this, for worked examples, and for the authoritative "
    "documentation of the library, format, tool or instrument involved. Read the primary source "
    "rather than a summary of it, and search again with different wording before concluding "
    "nothing exists.\n"
    "2. Ask the analyst lead with `message(to=\"lead\")` for the domain or convention call — the lead is "
    "reachable and knows this codebase.\n"
    "3. Reason to the best answer the evidence supports, and state the assumption you made — "
    "in the code, and in the test that covers it.\n"
    "When it stays genuinely unresolvable after all three, say so plainly and stop."
)


def _make_ask_human_handler(
    human_handler: HumanHandler | None,
    *,
    session_ref: Callable[[], Any] | None = None,
    lead: Any | None = None,
    model: str = "",
    monitor: Any | None = None,
) -> Callable[..., Awaitable[str]]:
    """Serve the coder's ``message(to="human")``: send it, return at once, deliver the reply later.

    Non-blocking like every other text (E12). The question travels the run's seat router (the
    lead's, or one made for this session), and the human's answer reaches the coder through
    ``session.send`` — steered into the running turn, or as its next turn when it has stopped.

    **Unattended** (no handler wired, the §9.8 headless fail-safe) is still classified HERE,
    before the MCP boundary flattens every exception to ``str(exc)``: the author is told what to
    do instead (``UNATTENDED_GUIDANCE``), ledger event ``coder.ask_human.unattended``, and the call
    stays a tool **error**, so nothing a human did not say is ever recorded as a reply. A channel
    fault now arrives later, as a notice delivered the same way an answer would be.
    """
    async def handler(message: str, *, kind: str = "blocked") -> str:
        from auto_research.hitl.router import SeatRouter

        query = HumanQuery(
            kind=kind if kind in ("clarify_science", "clarify_code", "blocked") else "blocked",
            message=message or "(no message provided)",
            asked_by="coder",
            model=model or "",
        )
        await _emit(
            monitor, "coder.ask_human", level=3,
            summary=f"coder raised to the human ({query.kind}): {_cap_text(message, 80)}",
            # The query's id: the human edge answers it by id (the UI's ``POST /answer``), and
            # ``run_access.open_questions`` lists it until a ``channel.reply*`` line names it.
            data={"kind": query.kind, "message": message, "query_id": query.id},
        )
        router = getattr(lead, "channel", None) if lead is not None else None
        if router is None or router.human_handler is None:
            from auto_research.run_control import RunControl

            ledger = monitor if callable(getattr(monitor, "record_now", None)) else None
            control = lead.ensure_run_control() if lead is not None else RunControl(ledger=ledger)
            router = SeatRouter(control, human_handler, monitor=monitor)

        async def deliver(text: str, _handles: tuple[str, ...], entry_kind: str) -> None:
            session = session_ref() if session_ref is not None else None
            label = "[Reply from the human]" if entry_kind == "reply" else "[Notice]"
            if entry_kind == "reply":
                await _emit(
                    monitor, "coder.ask_human.answer", level=3,
                    summary="human answered the coder", data={"answer": text, "query_id": query.id},
                )
            if session is not None and hasattr(session, "send"):
                await session.send(f"{label} {text}", mid_turn=True)

        try:
            router.ask_human(query, deliver=deliver)
        except HumanInputRequired as exc:
            await _emit(
                monitor, "coder.ask_human.unattended", level=3,
                summary="coder raised to a human on an unattended run; told to ground it itself",
                data={"kind": query.kind, "headline": query.headline, "query_id": query.id},
            )
            raise HumanInputRequired(UNATTENDED_GUIDANCE) from exc
        return (
            "Sent to the human. Keep working: the reply reaches you inside your turn, or as your "
            "next turn if you have stopped."
        )

    return handler




# ----------------------------------------------------------------------------
# Worktree + SDK session (the I/O edges — injectable for tests)
# ----------------------------------------------------------------------------


def _create_worktree(toolkit_root: Path, worktree_base: Path, branch: str) -> Path:
    """Create an isolated git worktree on a new branch (runtime git — §9.9, not §3).

    This is application code the runtime executes on ``research_toolkit``; it never
    touches master and never runs in the ``auto_research`` repo.
    """
    worktree_base.mkdir(parents=True, exist_ok=True)
    worktree_path = worktree_base / branch.replace("/", "_")
    subprocess.run(
        ["git", "worktree", "add", "-b", branch, str(worktree_path)],
        cwd=str(toolkit_root),
        check=True,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT_S,
    )
    return worktree_path


#: Longest one git call may take before it is an error (a toolkit tree is small; a hang is not work).
_GIT_TIMEOUT_S = 300


def _git_in(worktree: Path, *args: str) -> str:
    """Run one git command inside ``worktree`` (runtime git — §9.9, not §3). Raises on
    non-zero exit with stderr in the message."""
    # surrogateescape: a file holding a byte that is not UTF-8 shows up raw in a diff; strict
    # decoding stopped the failure reset before it cleaned the tree (B3c-1 review 12). A timeout:
    # a git call that hangs is an error, never a run that never ends.
    try:
        out = subprocess.run(
            ["git", *args], cwd=str(worktree), capture_output=True, text=True,
            errors="surrogateescape", timeout=_GIT_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as exc:
        _clear_index_lock(Path(worktree))  # the killed git cannot release it; nothing else holds it
        raise RuntimeError(f"git {' '.join(args[:3])} timed out after {_GIT_TIMEOUT_S}s in {worktree}") from exc
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {worktree}: {out.stderr.strip()}")
    return out.stdout


def _restore_owner_access(toolkit_root: Path) -> None:
    """Give the owner rwx on every folder under ``toolkit_root`` (``.git`` aside) and delete every
    entry that is neither a regular file, a folder nor a link — a FIFO, socket or device, which
    no toolkit holds and which hangs git (a FIFO named ``.gitignore`` blocked every git call,
    B3c-1 review 21). An explicit stack, skipping what it cannot open or change: best-effort, it
    never raises, so no single folder stops what comes after it."""
    import stat

    root = Path(toolkit_root).resolve()
    stack = [str(root)]
    while stack:
        folder = stack.pop()
        try:
            info = os.lstat(folder)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                continue
            if info.st_mode & 0o700 != 0o700:
                os.chmod(folder, info.st_mode | 0o700)
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name == ".git" and folder != str(root):
                        # A nested repository is never judged work, and one pointing at a crafted
                        # git dir hung every git call (B3c-1 review 22): gone, whatever its kind.
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                import shutil

                                shutil.rmtree(entry.path, ignore_errors=True)
                            else:
                                os.unlink(entry.path)
                        except OSError:
                            pass
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if not (folder == str(root) and entry.name == ".git"):
                            stack.append(entry.path)
                    elif not (entry.is_file(follow_symlinks=False) or entry.is_symlink()):
                        try:
                            os.unlink(entry.path)
                        except OSError:
                            pass
        except OSError:
            continue


def remove_untracked_ignores(toolkit_root: Path) -> list[str]:
    """Delete every ``.gitignore`` git does not track (``gate.untracked_ignore_files``), so the
    files it hid become plain untracked files that the reset's ``clean`` removes and that
    ``pending_changes`` sees. Returns what was removed."""
    from auto_research.sandbox.gate import untracked_ignore_files

    root = Path(toolkit_root)
    # git cannot list a folder it cannot read: owner access everywhere first, or a `.gitignore`
    # inside an unlistable folder is never found (B3c-1 review 20).
    _restore_owner_access(root)
    try:
        found = untracked_ignore_files(root)
    except (subprocess.CalledProcessError, OSError):
        return []  # not a repository: nothing git could hide
    except subprocess.TimeoutExpired:
        _clear_index_lock(root)
        raise
    import stat

    for rel in found:
        # Each folder on the way made its owner's again first: a folder the coder made read-only
        # would refuse the unlink and keep hiding what it hides (B3c-1 review 19).
        folder = root
        for part in Path(rel).parts[:-1]:
            folder = folder / part
            info = folder.lstat()
            if stat.S_ISDIR(info.st_mode) and info.st_mode & 0o700 != 0o700:
                folder.chmod(info.st_mode | 0o700)
        (root / rel).unlink(missing_ok=True)
    return found


def purge_bytecode(toolkit_root: Path) -> None:
    """Delete every ``*.pyc``/``*.pyo`` in the toolkit tree (``.git`` aside). Git ignores bytecode,
    so no gate, review or commit ever sees it, yet an import prefers a ``.pyc`` whose header
    matches its source, and a sourceless one at the toolkit root (first on workers'
    ``PYTHONPATH``) shadows any module — a planted one would run in place of the reviewed code
    (B3c-1 reviews 9-11). Each folder is made readable and writable to its owner before it is
    listed (a folder the coder made unlistable hid a ``.pyc`` Python still loaded), and any error
    raises: a purge that could not finish must stop the commit. Bytecode is regenerated on the next
    import; nothing else is touched (other ignored files may be the human's)."""
    import stat

    def clear(top: str) -> None:
        # An explicit stack, not recursion: a coder's `mkdir -p` a thousand levels deep must not
        # overflow the walk (B3c-1 review 14).
        stack = [top]
        while stack:
            folder = stack.pop()
            info = os.lstat(folder)
            if stat.S_ISLNK(info.st_mode):
                continue
            if info.st_mode & 0o700 != 0o700:
                os.chmod(folder, info.st_mode | 0o700)
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        if not (folder == top and entry.name == ".git"):
                            stack.append(entry.path)
                    elif entry.name.endswith((".pyc", ".pyo")):
                        os.unlink(entry.path)

    # Resolved: the configured root may itself be a link (it is on this host); links *inside* the
    # tree are not followed.
    root = Path(toolkit_root).resolve()
    if root.is_dir():  # no tree, no bytecode
        clear(str(root))

def _stage_judged(worktree: Path, manifest: dict[str, str]) -> None:
    """Put exactly the judged bytes in the index: each file read once, its hash checked against the
    manifest, written as a blob with no filters (``hash-object --no-filters``) and entered by path
    (``update-index --cacheinfo``). ``git add`` would apply ``.gitattributes`` conversions (an
    encoding, ``ident``, a filter) and commit bytes nobody scanned or tested (B3c-1 review 8)."""
    import hashlib
    import stat

    # Deletions first (as the export does): a file replacing a folder can only enter the index
    # once the folder's files have left it.
    for rel, entry in sorted(manifest.items(), key=lambda kv: (kv[1] != "deleted", kv[0])):
        if entry == "deleted":
            _git_in(worktree, "update-index", "--force-remove", "--", rel)
            continue
        if entry.startswith("link:"):
            raise RuntimeError(f"{rel} is a link; links are not committed")
        fd = os.open(worktree / rel, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            data = handle.read() if stat.S_ISREG(info.st_mode) else b""
        mode = stat.S_IMODE(info.st_mode)
        if f"{mode:o}:{hashlib.sha256(data).hexdigest()}" != entry:
            raise RuntimeError(f"the changeset changed after the CI pipeline judged it: [{rel!r}]")
        blob = subprocess.run(["git", "-C", str(worktree), "hash-object", "-w", "--no-filters", "--stdin"],
                              input=data, capture_output=True, check=True,
                              timeout=_GIT_TIMEOUT_S).stdout.decode().strip()
        git_mode = "100755" if mode & 0o111 else "100644"
        _git_in(worktree, "update-index", "--add", "--cacheinfo", f"{git_mode},{blob},{rel}")


def approve_edit(
    worktree: Path, *, message: str, manifest: dict[str, str] | None = None, base: str = "",
    target: ToolkitContract | None = None, trailers: Mapping[str, str] | None = None,
) -> str:
    """Land one atomic commit per tool on the worktree's branch (CLAUDE.md §9.9, step 6).

    ``trailers``: git trailers closing the message (``AR-Brief: spec1`` …), one per line after a blank
    line, each value on one line (the merge queue's receipt binding, ``merge_queue.landing_trailers``).

    The **only** place the runtime commits. Stages **exactly** the files the gate verified
    (``gate.collect_targets`` — every changed/new file under a ``*_utils`` package),
    explicit-path (``git add -- <paths>``, never ``git add -A``), so worker scratch outside a
    ``*_utils`` package can never leak into the commit. Commits with ``message`` as the
    subject on the branch the worktree is already checked out on, and returns the new commit
    sha.

    Pure git mechanics: it does **not** re-assert gate-/review-pass — the commit pipeline in
    ``propose_and_pr`` only reaches here on gate-pass ∧ review-pass (§9.9: commit ⇔ gate-pass
    ∧ co-lead review-pass). The runtime never merges and never touches master.

    ``target``: the toolkit the worktree is a tree of, whose packages count (the authoring session's,
    bound into its default commit; ``None`` only run by hand, ``gate._target``).
    """
    from auto_research.sandbox.gate import _target, changeset_manifest, collect_deleted, collect_targets

    target = _target(target)

    worktree = Path(worktree)
    _git_in(worktree, "reset", "-q")  # the index holds only what is staged below
    if manifest is not None:
        # [G3]: exactly what the gate judged, unchanged since — or no commit at all.
        if base and _git_in(worktree, "rev-parse", "HEAD").strip() != base:
            raise RuntimeError("HEAD moved after the CI pipeline judged the changeset; submit again")
        current = changeset_manifest(worktree, target)
        changed = sorted(k for k in set(manifest) | set(current) if manifest.get(k) != current.get(k))
        if changed:
            raise RuntimeError(f"the changeset changed after the CI pipeline judged it: {changed[:10]}")
        _stage_judged(worktree, manifest)
    else:
        rels = sorted(str(p.relative_to(worktree)) for p in collect_targets(worktree, target))
        # Deletions the gate saw are part of the change: `git add -- <path>` records a removal.
        rels += collect_deleted(worktree, target)
        if rels:
            _git_in(worktree, "--literal-pathspecs", "add", "--", *rels)
    if trailers:
        lines = [f"{key}: {' '.join(str(value).split())}" for key, value in trailers.items()]
        message = message.rstrip() + "\n\n" + "\n".join(lines) + "\n"
    # No repository hooks: a hook could change the index after the judged bytes were staged.
    _git_in(worktree, "-c", "core.hooksPath=/dev/null", "commit", "--no-verify", "-m", message)
    return _git_in(worktree, "rev-parse", "HEAD").strip()


class TreeReset(NamedTuple):
    """What :func:`_reset_direct_tree` did: the patch it saved, whether the tree was reset, and
    the error saving the patch raised (None when the save worked or was not attempted)."""

    patch: Path | None
    cleared: bool
    save_error: str | None = None


async def _reset_direct_tree(
    toolkit_root: Path,
    *,
    base_ref: str | None = None,
    artifact_dir: Path | None,
    monitor: Any | None = None,
    tool_spec: Any | None = None,
) -> TreeReset:
    """Reset the direct-branch toolkit checkout to ``base_ref`` after a **non-committed**
    authoring attempt (CLAUDE.md §9.9). The only place besides :func:`approve_edit` the runtime
    touches the toolkit tree — its counterpart on the failure path: a failed attempt leaves the
    live ``toolkit_root`` checkout dirty (modified ``lib``/``TOOL_MANIFEST`` + new untracked
    files), and — if the coder ran git itself despite the deny-rule — with an illegitimate
    commit. ``base_ref`` is HEAD recorded at the attempt's start (per-attempt, by
    :func:`propose_and_pr`); resetting to it (rather than ``HEAD``) **drops any coder commit**
    while preserving an earlier round's successful commit, and clears the dirty tree so
    re-running workers never see a phantom tool and the next attempt's clean-tree precondition
    holds. Falls back to ``HEAD`` when ``base_ref`` is unset. Before discarding, the attempt's
    full diff against ``base_ref`` (tracked edits, new untracked content, **and** any coder
    commit) is saved as a ``.patch`` under ``artifact_dir`` (the run's authoring dir, outside the
    toolkit) so the rejected work stays inspectable. Returns a :class:`TreeReset`: the patch's path
    (None when nothing was saved) and whether the tree was reset. A reset that failed after the
    patch was saved still returns the patch (C2b), so the lead can be told where the work is and
    that the tree may still hold it; a save that failed before a reset that worked is returned as
    ``save_error`` (C2c). Best-effort: any failure is logged and swallowed — cleanup
    must never mask the caller's result or re-raise.
    """
    toolkit_root = Path(toolkit_root)
    reset_to = base_ref or "HEAD"
    try:
        sid = getattr(tool_spec, "id", None) or "tool"
        patch_path = _save_diff_and_reset(
            toolkit_root, reset_to, artifact_dir,
            patch_prefix="tool_author_failed", spec_id=str(sid),
        )
        await _emit(
            monitor, "coder.tree_reset", level=4,
            summary=f"reset {toolkit_root.name} to {reset_to[:10]} after a non-committed authoring attempt",
            data={"patch": str(patch_path) if patch_path else None},
        )
        return TreeReset(patch_path, True)
    except Exception as exc:  # noqa: BLE001 — cleanup must never mask the caller's result
        if isinstance(exc, PatchSaveFailed):
            # The tree was reset; only its patch is missing (C2c), so this is no failed reset.
            await _emit(
                monitor, "coder.tree_reset", level=3,
                summary=f"reset {toolkit_root.name} to {reset_to[:10]}; saving its patch failed: "
                        f"{type(exc).__name__}: {exc}",
                data={"patch": None, "save_error": repr(exc)},
            )
            return TreeReset(None, True, f"{type(exc).__name__}: {exc}")
        # Any other error leaves the tree's state unknown, so it counts as a failed reset (C2d).
        patch_path = exc.patch if isinstance(exc, TreeResetFailed) else None
        await _emit(
            monitor, "coder.tree_reset.error", level=3,
            summary=f"working-tree reset failed: {type(exc).__name__}: {exc}",
            data={"error": repr(exc), "patch": str(patch_path) if patch_path else None},
        )
        return TreeReset(patch_path, False)


class PatchSaveFailed(RuntimeError):
    """Saving the patch in :func:`_save_diff_and_reset` failed; the reset after it worked (C2d)."""


class TreeResetFailed(RuntimeError):
    """The reset in :func:`_save_diff_and_reset` failed; ``patch`` is the patch saved before it."""

    def __init__(self, message: str, *, patch: Path | None) -> None:
        super().__init__(message)
        self.patch = patch


def _save_diff_and_reset(
    toolkit_root: Path,
    reset_to: str,
    artifact_dir: Path | None,
    *,
    patch_prefix: str,
    spec_id: str = "tool",
) -> Path | None:
    """Save the working-tree diff vs ``reset_to`` as a ``.patch`` under ``artifact_dir`` (outside
    the toolkit, so the artifact never re-dirties the tree), then ``git reset --hard reset_to`` +
    ``git clean -fd``. Returns the patch path (or ``None`` when there was nothing to save).

    The shared core of the failed-attempt reset (:func:`_reset_direct_tree`) and the resume-time
    heal it once served. Everything is staged first so the diff captures
    new untracked files (and any coder commit, diffed against ``reset_to``); the reset unstages
    it. Raises on a git failure — the caller decides whether to swallow it; a failure of the
    reset itself raises :class:`TreeResetFailed`, carrying the patch already saved, and a failed
    save before a reset that worked raises :class:`PatchSaveFailed` (C2d), so a caller can tell a
    reset tree from a dirty one.
    """
    toolkit_root = Path(toolkit_root)
    patch_path: Path | None = None
    save_error: Exception | None = None
    try:
        if artifact_dir is not None:
            artifact_dir = Path(artifact_dir)
            ad, tr = artifact_dir.resolve(), toolkit_root.resolve()
            if ad != tr and tr not in ad.parents:
                _git_in(toolkit_root, "add", "-A")
                diff = _git_in(toolkit_root, "diff", "--cached", reset_to)
                if diff.strip():
                    artifact_dir.mkdir(parents=True, exist_ok=True)
                    path = artifact_dir / f"{patch_prefix}_{spec_id}_{uuid.uuid4().hex[:8]}.patch"
                    path.write_text(diff, encoding="utf-8", errors="surrogateescape")
                    patch_path = path  # named only once written, so no caller cites a missing file
    except Exception as exc:  # noqa: BLE001 — raised below as PatchSaveFailed, once the reset ran
        save_error = exc
    finally:
        # The reset runs whatever happened to the patch: keeping the rejected work inspectable
        # never outranks removing it from the tree workers import. Folders first made the owner's
        # again (the purge's walk does it): a folder the coder made read-only or unlistable
        # stopped `reset` and `clean` (B3c-1 review 13).
        # Each step on its own: one failing (a path too long to walk) never skips the other.
        try:
            remove_untracked_ignores(toolkit_root)  # what it hid is cleaned below
        except Exception:  # noqa: BLE001 — nothing may stand between a rejected attempt and its reset
            pass
        try:
            purge_bytecode(toolkit_root)
        except Exception:  # noqa: BLE001 — the reset below reports what it still cannot undo
            pass
        try:
            _git_in(toolkit_root, "reset", "--hard", reset_to)
            _git_in(toolkit_root, "clean", "-ffd")  # -ff: a nested repository a coder left goes too
            # An error here reaches `_reset_direct_tree`'s handler and its monitor event; workers
            # read no in-tree bytecode anyway (PYTHONPYCACHEPREFIX).
            purge_bytecode(toolkit_root)
        except Exception as exc:
            raise TreeResetFailed(f"{type(exc).__name__}: {exc}", patch=patch_path) from exc
    if save_error is not None:
        raise PatchSaveFailed(f"{type(save_error).__name__}: {save_error}") from save_error
    return patch_path


_BASE_REF_FILE = "current_base_ref"


def _is_ancestor(root: Path, ref: str, head: str) -> bool:
    """Whether ``ref`` names a commit that ``head`` descends from (or is)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "merge-base", "--is-ancestor", ref, head],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return False
    return proc.returncode == 0


def _base_ref_path(worktree_base: Path, toolkit: str | None = None, link: str | None = None) -> Path:
    """Where the per-attempt authoring base-ref is persisted, so a resume after a hard-kill can
    reset the branch to exactly the killed attempt's start. With ``toolkit`` and ``link`` (a
    merge-queue session, row K2): that link's own record, ``authoring_<toolkit>_<link>_base_ref``.

    **Beside the ledger** when the authoring dir is a run's (``runs/<run>/authoring``): that dir is
    writable to the Claude author's jail, and a resume runs ``git reset`` to whatever this file
    says, so a forged ref would move the branch outside the gate (F27, 2026-10-06). An authoring dir
    outside a runs tree (a standalone benchmark trial) keeps it there.
    """
    from auto_research.sandbox.merge_queue import link_name

    base = Path(worktree_base)
    name = _BASE_REF_FILE if link is None else f"{link_name(toolkit or 'toolkit')}_{link_name(link)}_base_ref"
    if base.name == "authoring" and base.parent.parent.name == "runs":
        from auto_research.sandbox.workspace import record_beside

        return record_beside(base.parent, f"authoring_{name}", legacy_ok=False)
    return base / name


def _read_persisted_base_ref(run_directory: Path, toolkit: str | None = None, link: str | None = None) -> str | None:
    """Read the base-ref persisted by :func:`build_authoring_session` for the last attempt (of
    ``toolkit``'s ``link``, a merge-queue session), or None."""
    try:
        text = _base_ref_path(Path(run_directory) / "authoring", toolkit, link).read_text(encoding="utf-8").strip()
        return text or None
    except OSError:
        return None


# ----------------------------------------------------------------------------
# Submission snapshots — the checkpoint just before the gate scans (§9.9)
# ----------------------------------------------------------------------------
#
# Coding is the run's most expensive chunk, and everything between "coder starts" and
# "approve_edit commits" was volatile: a crash anywhere in an attempt — including a review-time
# provider failure on an already gate-passed tree — reset the tree to the base ref and forced a
# full re-authoring. A *submission* is the natural durability boundary: the tree state the lead
# judged worth gating. So every submit persists the working tree as a patch (plus the verdicts
# it earned) under the run's authoring dir, and a resumed attempt for the same tool on the same
# base ref restores the latest submission and continues, re-running the gate on the restored
# tree — no stored verdict is ever trusted (the checkpoint sits BEFORE the scan by design, so
# ``commit ⇔ gate ∧ review`` stays defined over the live tree).

_SUBMISSIONS_DIR = "submissions"


def _submissions_dir(worktree_base: Path, tool_name: str) -> Path:
    return Path(worktree_base) / _SUBMISSIONS_DIR / tool_name


def _load_snapshot_state(snap_dir: Path) -> dict | None:
    try:
        state = json.loads((snap_dir / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    # The folder is writable to the coder: a state of any other shape is no state at all.
    submits = state.get("submits") if isinstance(state, dict) else None
    if not (isinstance(submits, list) and submits and all(isinstance(e, dict) for e in submits)):
        return None
    return state


def _write_snapshot_state(snap_dir: Path, state: dict) -> None:
    snap_dir.mkdir(parents=True, exist_ok=True)
    (snap_dir / "state.json").write_text(json.dumps(state, indent=1), encoding="utf-8")


def _working_tree_patch(worktree: Path, base_ref: str) -> str:
    """The full diff of the working tree vs ``base_ref`` — tracked edits AND untracked files —
    leaving the tree byte-identical: stage everything, diff the index, unstage."""
    _git_in(worktree, "add", "-A")
    try:
        return _git_in(worktree, "diff", "--cached", base_ref)
    finally:
        _git_in(worktree, "reset", "--quiet", base_ref)


def save_submission_snapshot(
    worktree: Path, worktree_base: Path, tool_spec: ToolSpec, *, base_ref: str, branch: str,
) -> dict | None:
    """Persist the current working tree as this tool's latest submission. Returns the new
    submit entry (its verdict fields filled in later), or None when there is nothing to save.
    Best-effort by the caller's choice — a snapshot failure must never block a submit."""
    snap_dir = _submissions_dir(worktree_base, tool_spec.proposed_tool_name)
    diff = _working_tree_patch(worktree, base_ref)
    if not diff.strip():
        return None
    state = _load_snapshot_state(snap_dir) or {
        "tool_name": tool_spec.proposed_tool_name,
        "target_domain": tool_spec.target_domain,
        "tool_spec_id": tool_spec.id,
        "branch": branch,
        "base_ref": base_ref,
        "submits": [],
    }
    if state.get("base_ref") != base_ref:
        # A chain-mate committed since these snapshots were taken: they can never be restored,
        # so start this tool's record fresh at the current base.
        state = {**state, "base_ref": base_ref, "submits": []}
    index = len(state["submits"]) + 1
    patch_name = f"submit_{index:02d}.patch"
    snap_dir.mkdir(parents=True, exist_ok=True)
    (snap_dir / patch_name).write_text(diff, encoding="utf-8", errors="surrogateescape")
    entry = {"index": index, "patch": patch_name, "gate_passed": None, "review_approved": None,
             "review_issues": []}
    state["submits"].append(entry)
    _write_snapshot_state(snap_dir, state)
    return entry


def _update_last_submission(worktree_base: Path, tool_name: str, **fields: Any) -> None:
    """Record a gate/review outcome onto the latest submission's state (best-effort)."""
    snap_dir = _submissions_dir(Path(worktree_base), tool_name)
    try:
        state = _load_snapshot_state(snap_dir)
        if state is None:
            return
        state["submits"][-1].update(fields)
        _write_snapshot_state(snap_dir, state)
    except Exception:  # noqa: BLE001 — a record of the outcome never decides the outcome
        pass


def find_submission_snapshot(
    worktree_base: Path, tool_name: str, *, base_ref: str
) -> tuple[Path, dict] | None:
    """The latest restorable submission for ``tool_name``: its state must record exactly the
    current ``base_ref`` — the condition that makes a restore safe (the patch re-applies onto
    the very tree state it was taken from, chains included)."""
    snap_dir = _submissions_dir(Path(worktree_base), tool_name)
    state = _load_snapshot_state(snap_dir)
    if state is None or state.get("base_ref") != base_ref:
        return None
    name = state["submits"][-1].get("patch")
    if not isinstance(name, str) or Path(name).name != name or name in ("", ".", ".."):
        return None  # a plain file name inside this snapshot folder, nothing else
    patch = snap_dir / name
    return (patch, state) if patch.is_file() and not patch.is_symlink() else None


def restore_submission_snapshot(worktree: Path, patch: Path) -> None:
    """Apply the persisted submission onto the clean tree at its base ref (working-tree write
    only — never a commit; ``approve_edit`` stays the sole commit path). Raises on failure so
    the caller can discard the snapshot and start clean."""
    _git_in(worktree, "apply", "--whitespace=nowarn", str(patch))


def discard_submission_snapshots(worktree_base: Path, tool_name: str) -> None:
    """Remove a tool's snapshot record (on commit — the work now lives in git — or on a failed
    restore). Best-effort."""
    import shutil

    shutil.rmtree(_submissions_dir(Path(worktree_base), tool_name), ignore_errors=True)


def committed_environments(toolkit_root: Path, manifest: dict[str, str],
                           target: ToolkitContract | None = None) -> list[str]:
    """The environment ids a commit concerns (env plan B3c-4): every definition it changed (and did
    not delete) and the environment every package of ``target`` (the session's toolkit; ``None`` only
    run by hand, ``gate._target``) it changed names in ``tool_config.yaml``."""
    from auto_research.sandbox.env_build import _NAME
    from auto_research.sandbox.gate import _ENV_DEF_RE, _in_package, _package_env, _target

    target = _target(target)
    toolkit_root = Path(toolkit_root)
    ids: set[str] = set()
    for path in manifest:
        if match := _ENV_DEF_RE.match(path):
            ids.add(match.group(1))
        elif _in_package(path, target):
            env = _package_env(toolkit_root / path.split("/", 1)[0])
            if env and _NAME.fullmatch(env):
                ids.add(env)
    return sorted(i for i in ids if (toolkit_root / "envs" / i / "env.yaml").is_file())


def deleted_environments(toolkit_root: Path, manifest: dict[str, str]) -> list[str]:
    """The environment ids whose definition a commit deleted (its ``env.yaml`` is gone)."""
    from auto_research.sandbox.gate import _ENV_DEF_RE

    ids = {m.group(1) for path, entry in manifest.items()
           if entry == "deleted" and (m := _ENV_DEF_RE.match(path)) and path.endswith("/env.yaml")}
    return sorted(i for i in ids if not (Path(toolkit_root) / "envs" / i / "env.yaml").exists())


#: Said with a build that failed over a build of an earlier definition put back in use (D3b).
PREVIOUS_IN_USE = " The previous build stays in use; its results are flagged untested env."


def earlier_build_in_use(env_id: str, digest: str | None) -> bool:
    """Whether ``ar-<env_id>`` is a build of another definition than ``digest`` (``None``: the
    definition does not read or validate) that stays in the catalogue, read as superseded (D3c)."""
    from auto_research.env import agent_conda_dir
    from auto_research.sandbox.env_build import build_record

    prefix = agent_conda_dir() / "envs" / f"ar-{env_id}"
    record = build_record(agent_conda_dir(), prefix)
    return bool(record) and record.get("definition_sha256") != digest and (
        record.get("base") is not None or prefix.is_dir())


def restored_summary(result: dict[str, Any]) -> str:
    """The one line a kept build put back is logged as (D3c)."""
    return f"restored kept build {result['restored']} as {result['name']} (built earlier from this definition)"

#: Seconds between ``env.build.progress`` events while environment builds run (D1/D1b ruling: 5 min).
BUILD_HEARTBEAT_S = 300.0


async def run_builds(builds: Any, *, record: Any, runner: Any) -> Any:
    """``builds(on_start)`` in a worker thread, with the ledger told what it builds (D1/D1b).

    ``on_start(env_id, cause)`` (called from the thread as a fresh build begins) schedules, on the loop,
    the record of ``env.build.start`` and then the state the heartbeat reads (the latest build
    started, kept on the latest start), so a heartbeat never names a build before its start line has
    landed; the thread never waits for the record, but before ``run_builds`` returns (or raises the
    builds' exception) it awaits every start record on the loop, so each ``env.build.start`` lands
    before the caller records the result and none is lost when the loop ends. No bound: the start
    record is the ledger the caller writes next. A cancel does not wait for a start line. Every :data:`BUILD_HEARTBEAT_S` the build still running records
    ``env.build.progress``. Both are best effort: a progress note never changes what is built.
    ``record(event, *, level, summary, data)`` is the caller's ledger. A cancel (a /stop) stops
    ``runner``'s commands and re-raises; the builds' own exception propagates.
    """
    loop = asyncio.get_running_loop()
    building: dict[str, Any] = {}  # the latest build started: its env, cause and start time
    starts: list[Any] = []  # the futures of the scheduled start records, awaited on the way out

    async def record_start(env_id: str, cause: str | None, since: float) -> None:
        try:
            await record("env.build.start", level=2, summary=f"Building ar-{env_id} ({cause})",
                         data={"env": env_id, "cause": cause})
        except Exception:  # noqa: BLE001 — best effort: the start line never decides the builds
            pass
        # Only now may a heartbeat name this build; two starts' records may finish out of order.
        if since >= building.get("since", since):
            building.update(env=env_id, cause=cause, since=since)

    def on_start(env_id: str, cause: str | None) -> None:
        since = time.monotonic()
        coro = record_start(env_id, cause, since)
        try:  # the thread never waits on the record's future: a closed loop (a /stop) would hang it
            starts.append(asyncio.run_coroutine_threadsafe(coro, loop))
        except Exception:  # noqa: BLE001 — the loop is closed
            coro.close()

    task = asyncio.ensure_future(asyncio.to_thread(builds, on_start))
    started = time.monotonic()
    try:
        while not (await asyncio.wait({task}, timeout=BUILD_HEARTBEAT_S))[0]:
            env_id = building.get("env")
            minutes = (time.monotonic() - started) / 60
            try:
                await record(
                    "env.build.progress", level=2,
                    summary=(f"Environment builds still running ({minutes:.0f} min)"
                             + (f"; the latest build started was ar-{env_id}, "
                                f"{(time.monotonic() - building['since']) / 60:.0f} min ago"
                                if env_id else "")),
                    data={"env": env_id, "cause": building.get("cause"),
                          "seconds": round(time.monotonic() - started, 1)},
                )
            except Exception:  # noqa: BLE001 — a progress note never decides the builds
                pass
    except asyncio.CancelledError:
        runner.stop()
        task.cancel()
        raise
    await asyncio.gather(*(asyncio.wrap_future(f) for f in starts))  # record_start never raises
    return task.result()


async def build_commit_environments(toolkit_root: Path, manifest: dict[str, str] | None,
                                    target: ToolkitContract | None, *, monitor: Any, commit_sha: str) -> str:
    """Build the environments a landed commit concerns (B3c-4) from the root checkout ``toolkit_root``
    it fast-forwarded (``manifest``: the commit against its parent, ``merge_queue.commit_manifest``),
    before the registry reloads, so the catalogue lists them; each build and each definition it deleted
    recorded on ``monitor`` under ``commit_sha``; returns the note for the holder. The one build of a
    landing (``AuthoringSession.commit``), of K8's adoption at a resume (``AuthoringSession.adopt``)
    and of a stopped holder's commit adopted at a resume (``units.pipeline.Pipeline.close_stopped``,
    row S5)."""
    if not manifest:
        return ""
    from auto_research.sandbox.env_build import StoppableRunner, forget

    runner = StoppableRunner()
    dropped: list[str] = []
    try:
        env_ids = committed_environments(toolkit_root, manifest, target)
        deleted = deleted_environments(toolkit_root, manifest)
        if deleted:
            from auto_research.env import agent_conda_dir

            for env_id in deleted:
                if forget(agent_conda_dir(), env_id):  # recorded as it happens, whatever follows
                    dropped.append(env_id)
                    await _emit(monitor, "env.forget", level=3,
                                summary=f"ar-{env_id} removed from the catalogue",
                                data={"commit_sha": commit_sha, "env": env_id})
        async def record(event: str, *, level: int, summary: str, data: dict) -> None:
            await _emit(monitor, event, level=level, summary=summary,
                        data={"commit_sha": commit_sha, **data})

        # A commit's build can take half an hour as well: the same start and heartbeat events
        # as the launch reconcile (D1b).
        results = (await run_builds(
            lambda on_start: build_committed_environments(
                toolkit_root, env_ids, runner=runner, on_start=on_start),
            record=record, runner=runner,
        ) if env_ids else [])
    except asyncio.CancelledError:
        runner.stop()  # a stop ends the build's conda and pip, not only this coroutine
        # The commit stands without its environments: said in the ledger; the launch drift
        # check (B3c-5) builds a committed definition whose record is missing or stale.
        await asyncio.shield(_emit(
            monitor, "env.build.error", level=3,
            summary="stopped while building the commit's environments; they are built at the next launch",
            data={"commit_sha": commit_sha, "error": "stopped"}))
        raise
    except Exception as exc:  # noqa: BLE001 — the commit has landed; a build problem is a note
        await _emit(monitor, "env.build.error", level=3,
                    summary=f"environments not built: {type(exc).__name__}: {_cap_text(str(exc), 200)}",
                    data={"commit_sha": commit_sha, "error": repr(exc)})
        removed = f" Removed from the catalogue: {', '.join(f'ar-{i}' for i in dropped)}." if dropped else ""
        return (f" The commit's environments were not built ({type(exc).__name__}: "
                f"{_cap_text(str(exc), 300)}); the commit stands. State this in your report.{removed}")
    for result in results:
        await _emit(
            monitor, ("env.restored" if result.get("restored") else "env.build") if result["ok"]
            else "env.build.error", level=3,
            summary=(restored_summary(result) if result.get("restored") else
                     f"built {result['name']} in {result['seconds']}s" if result["ok"]
                     else f"ar-{result['env']} did not build: {_cap_text(result['error'], 200)}"
                     + (PREVIOUS_IN_USE if result.get("previous_in_use") else "")),
            data={"commit_sha": commit_sha, **result},
        )
    built = [r["name"] for r in results if r["ok"] and not r.get("restored")]
    restored = [r["name"] for r in results if r["ok"] and r.get("restored")]
    failed = [r for r in results if not r["ok"]]
    note = f" Environment{'s' if len(built) > 1 else ''} built: {', '.join(built)}." if built else ""
    if restored:
        note += (f" Environment{'s' if len(restored) > 1 else ''} restored from a kept build of "
                 f"{'their' if len(restored) > 1 else 'its'} definition: {', '.join(restored)}.")
    if dropped:
        note += f" Removed from the catalogue (definition deleted): {', '.join(f'ar-{i}' for i in dropped)}."
    for result in failed:
        note += (f" The environment ar-{result['env']} did not build ({_cap_text(result['error'], 300)}); "
                 "the commit stands." + (PREVIOUS_IN_USE if result.get("previous_in_use") else "")
                 + " State this in your report.")
    return note


def build_committed_environments(
    toolkit_root: Path, env_ids: list[str], *, runner: Any = None, on_start: Any = None,
) -> list[dict[str, Any]]:
    """Build each committed definition into the runtime's agent conda dir (``ar-<env_id>``), as
    the catalogue and ``use_env`` read them; a rebuild moves the previous build aside. One result
    per id: ``ok``, the environment name, its definition digest, seconds, or the error, and
    ``fresh`` (the reason, :func:`env_build.build`'s ``on_build``) when a fresh build started rather
    than an intact prefix being reused — set as it starts, so a failed build carries it too. Blocking. ``on_start(env_id, reason)``, when given, is called from
    this thread as a fresh build begins (D1/D1b)."""
    from auto_research.env import agent_conda_dir, conda_executable, declared_externals, human_environments
    import subprocess as _subprocess

    from auto_research.sandbox.env_build import PACKAGE_ARCHIVE, build, read_definition

    runner = runner or _subprocess.run
    bases = human_environments()
    externals = declared_externals()
    results: list[dict[str, Any]] = []
    for env_id in env_ids:
        if getattr(runner, "stopped", False):
            break  # a stop ends the remaining builds before any moves its predecessor aside
        started = time.monotonic()
        entry: dict[str, Any] = {"env": env_id}

        def on_build(reason: str, env_id: str = env_id, entry: dict[str, Any] = entry) -> None:
            entry["fresh"] = reason
            if on_start is not None:
                on_start(env_id, reason)

        try:
            definition = read_definition(Path(toolkit_root) / "envs" / env_id)
            entry["definition_sha256"] = definition.digest()
            environment = build(definition, conda_dir=agent_conda_dir(), conda_exe=conda_executable(),
                                base_envs=bases, externals=externals, runner=runner,
                                on_build=on_build, package_archive=agent_conda_dir() / PACKAGE_ARCHIVE,
                                on_restore=lambda kept, entry=entry: entry.update(restored=kept))
            entry.update(ok=True, name=environment.name, prefix=str(environment.prefix))
        except Exception as exc:  # noqa: BLE001 — a failed build is reported; the commit stands
            entry.update(ok=False, error=f"{type(exc).__name__}: {str(exc)[-600:]}")
            # A build of an earlier definition put back in use (D3b): said wherever this is.
            if earlier_build_in_use(env_id, entry.get("definition_sha256")):
                entry["previous_in_use"] = True
        entry["seconds"] = round(time.monotonic() - started, 1)
        results.append(entry)
    return results


def reconcile_environments(
    toolkit_root: Path, *, runner: Any = None, on_start: Any = None,
) -> list[dict[str, Any]]:
    """Every environment definition on the toolkit branch against its build, at launch (B3c-5).

    - a definition that does not validate → ``failed``; its build is left as it is;
    - a record missing or naming another definition (a commit build that was stopped, a definition
      changed by hand) → built (``cause``: ``missing`` / ``stale``);
    - a built prefix that no longer holds what its lock names, or whose installed distributions
      differ from those recorded at its build (**drift**: only a human can cause it, e.g. ``pip
      install`` by hand) → that state's lock saved in the lock store, the prefix kept as
      ``ar-<id>.drift-<fp8>``, a fresh build from the unchanged definition; when that build fails
      the drifted prefix is put back and stays in use;
    - every other definition goes through :func:`env_build.build`, which reuses an intact prefix and
      refreshes its record (activation, boot file, externals);
    - a built environment whose declared externals' stamps changed → reported and recorded.

    One result per definition (``status``: ``ok``, ``built``, ``restored`` — a kept build of this
    definition put back, its name in ``restored`` —, ``drift``, ``external_changed``, ``failed``).
    Blocking; never raises for one environment. ``on_start(env_id, cause)``, when given, is called
    from this thread as each fresh build begins (``cause``: ``missing``, ``stale``, ``drift``, or
    what :func:`env_build.build` found: ``interrupted``); a reused prefix
    is not announced (D1/D1b)."""
    from auto_research.env import agent_conda_dir, declared_externals, human_environments
    from auto_research.sandbox import env_build as B
    from auto_research.sandbox.envs import _external_stamp

    envs_dir = Path(toolkit_root) / "envs"
    ids = sorted(p.name for p in envs_dir.iterdir() if (p / "env.yaml").is_file()) if envs_dir.is_dir() else []
    conda_dir = agent_conda_dir()
    externals = declared_externals()
    bases = human_environments()
    results: list[dict[str, Any]] = []
    causes: dict[str, str | None] = {}
    for env_id in ids:
        if getattr(runner, "stopped", False):
            break  # a stop leaves the remaining environments exactly as they are
        prefix = conda_dir / "envs" / f"ar-{env_id}"
        try:
            problems = B.validate(envs_dir / env_id, base_envs=bases, externals=externals)
            if problems:
                results.append({"env": env_id, "status": "failed", "error": "; ".join(problems)[-600:],
                                **({"previous_in_use": True} if earlier_build_in_use(env_id, None) else {})})
                continue
            definition = B.read_definition(envs_dir / env_id)
            record = B.build_record(conda_dir, prefix)
            current = record is not None and record.get("definition_sha256") == definition.digest()
            if definition.base or not current or not prefix.is_dir():
                causes[env_id] = ("stale" if record is not None and not current else
                                  "missing" if record is None or not definition.base else None)
                continue
            drift = None
            try:
                B.verify(definition, prefix)
            except B.BuildMismatch as exc:
                drift = str(exc)[-1500:]
            if drift is None and (before := B.recorded_dists(conda_dir, prefix)) is not None:
                now = B.installed_dists(prefix)
                if now != before:
                    added, removed = sorted(set(now) - set(before)), sorted(set(before) - set(now))
                    drift = f"installed distributions changed: added {added[:20]}; removed {removed[:20]}"
            if drift is None:
                causes[env_id] = None
                continue
            if on_start is not None:
                on_start(env_id, "drift")
            results.append(_rebuild_drifted(toolkit_root, env_id, prefix, record, drift, runner=runner,
                                            conda_dir=conda_dir, externals=externals, bases=bases))
        except Exception as exc:  # noqa: BLE001 — one environment's trouble is reported, never the launch's
            results.append({"env": env_id, "status": "failed", "error": f"{type(exc).__name__}: {str(exc)[-600:]}"})
    started = ((lambda env_id, reason: on_start(env_id, causes.get(env_id) or reason))
               if on_start is not None else None)
    built = (build_committed_environments(toolkit_root, list(causes), runner=runner, on_start=started)
             if causes else [])
    for entry in built:
        # The reconcile's own reading, else what `build` found (D1b: a prefix gone): either way a
        # fresh build reads `built`.
        cause = causes.get(entry["env"]) or entry.get("fresh")
        # A kept build of this definition put back is one event of its own: nothing was built (D3c).
        status = ("restored" if entry.get("restored") else "built" if cause else "ok") if entry["ok"] else "failed"
        result = {**entry, "status": status, **({"cause": cause} if cause else {})}
        if entry["ok"]:
            changed = _external_changes(conda_dir, conda_dir / "envs" / f"ar-{entry['env']}", externals, B, _external_stamp)
            if changed and status == "ok":
                result = {"env": entry["env"], "status": "external_changed", "externals": changed}
        results.append(result)
    return results


def _external_changes(conda_dir: Path, prefix: Path, externals: dict, B: Any, stamp: Any) -> list[str]:
    """Which declared externals of a built environment changed since last recorded; the record
    then holds the new stamps (an external cannot be rebuilt, only reported)."""
    record = B.build_record(conda_dir, prefix)
    if record is None:
        return []
    names = [n for n in record.get("externals") or [] if isinstance(n, str) and n in externals]
    stamps = {n: stamp(externals[n])["stamps"] for n in names}
    seen = record.get("external_stamps")
    if seen != stamps:
        B._write_record(conda_dir, prefix, {**record, "external_stamps": stamps})
    if not isinstance(seen, dict):
        return []
    # An external added to or removed from the definition is a new baseline, not a change.
    return sorted(n for n in set(seen) & set(stamps) if seen[n] != stamps[n])


def _rebuild_drifted(toolkit_root: Path, env_id: str, prefix: Path, record: dict, drift: str, *,
                     runner: Any, conda_dir: Path, externals: dict, bases: dict) -> dict[str, Any]:
    """Save the drifted state's lock, keep the prefix aside, build fresh; on a failed build put the
    drifted prefix and its record back, so the environment stays usable (and is reported)."""
    from auto_research.env import env_lock_dir
    from auto_research.sandbox import env_build as B
    from auto_research.sandbox.envs import Environment, write_lock

    listed = next((e for e in B.built_environments(conda_dir, externals, bases) if e.name == f"ar-{env_id}"), None)
    fp = write_lock(listed or Environment(name=f"ar-{env_id}", prefix=prefix, owner="pipeline"),
                    env_lock_dir()).stem  # the drifted state stays rebuildable, activation included
    kept = prefix.with_name(f"{prefix.name}.drift-{fp[:8]}")
    if kept.exists():
        kept = kept.with_name(f"{kept.name}-{uuid.uuid4().hex[:6]}")
    prefix.rename(kept)
    builds = build_committed_environments(toolkit_root, [env_id], runner=runner)
    built = builds[0] if builds else {"ok": False, "error": "stopped before the rebuild"}
    result = {"env": env_id, "status": "drift", "diff": drift, "fingerprint": fp, "rebuilt": built["ok"]}
    if built["ok"]:
        return {**result, "kept": str(kept), "name": built["name"],
                **({"restored": built["restored"]} if built.get("restored") else {})}
    if os.path.lexists(prefix):
        B._remove_tree(prefix)
    kept.rename(prefix)
    B._write_record(conda_dir, prefix, record)
    return {**result, "error": built["error"]}


# Captured so ``propose_and_pr``'s ``approve_edit`` parameter (a test seam) can default to
# the real implementation without the local name shadowing the module-level function.
_DEFAULT_APPROVE_EDIT = approve_edit






#: Variable-name prefixes of editor and agent tooling (the harness's own among them), dropped from
#: what the activation sets (see ``_author_env``).
_HOST_TOOLING_PREFIXES = ("CLAUDE", "COPILOT", "VSCODE")


def _author_private_at(worktree_base: Path | None, toolkit_root: Path) -> Path | None:
    """Where the Claude author's private folders go (``runner.private_folders``): its artifacts
    dir, never inside the toolkit.

    A caller with no artifacts dir falls back to the toolkit root as ``worktree_base``; a folder
    there would dirty the tree the gate scans, so that case gets none.
    """
    if worktree_base is None:
        return None
    base = Path(worktree_base).resolve()
    tree = Path(toolkit_root).resolve()
    if base == tree or base.is_relative_to(tree):
        return None
    return base


def _author_env(
    toolkit_root: Path, private_at: Path | None = None, active_bin: Path | None = None, *,
    home: Path | None = None, target: ToolkitContract,
) -> dict[str, str] | None:
    """The environment the SDK author's ``Bash`` runs in — **the toolkit's default environment, as
    the analyst shell and the gate start it** (CLAUDE.md §9.4): its activation's variables (sourced
    by the shared launcher inside the analysis jail and read back: ``runner.analysis_activation_env``;
    what it derived from that jail's home rewritten onto ``home``, the author's own jail home), its
    interpreter first on ``PATH`` (so ``python``/``pytest`` carry its stack and externals), and
    ``toolkit_root`` on ``PYTHONPATH``. Without this the author would run in the orchestration env
    (no science stack) and could not run the real tests it authors — only the gate could — so it
    would be blind to import-time failures (§9.4 the author and the analysts are the only
    code-runners; both must share the analyst env).

    Best-effort: returns ``None`` when the default environment cannot be resolved or sourced (only
    ``PATH`` with ``active_bin`` first when that is given), so unit tests and science-stack-free
    setups still build options.

    Never a copy of this process's environment: every name returned joins the author's pass-list
    (``agent_env.agent_env_names``), which is all its jail keeps, so the launching terminal's
    host-tooling variables (``CLAUDE_CODE_EXECPATH``, Copilot's, VS Code's; measured 2026-09-03, run
    fbb93f26, seq 922) and every ``.env`` key stay out by construction. Such names set by the
    activation itself are dropped too (:data:`_HOST_TOOLING_PREFIXES`): a ``CLAUDE_*`` variable here
    would also steer the harness's own CLI.

    ``active_bin`` (env plan B3c-3) goes first on ``PATH``: the folder ``cand_env_activate`` fills
    with wrappers for a candidate environment, empty until then, so plain ``python``/``pytest``
    follow the coder's activation without a restart.
    """
    import os

    cfg = _orchestration_config()
    try:
        from auto_research.env import analysis_environment
        from auto_research.sandbox.runner import analysis_activation_env

        # ``target``: the session's toolkit, whose default environment the author's shell runs in.
        environment = analysis_environment(cfg, target)
        env = analysis_activation_env(cfg, home=str(home) if home is not None else None, contract=target)
    except Exception:  # noqa: BLE001 — the parent's PATH rather than fail the whole options build
        if active_bin is None:
            return None
        return {"PATH": f"{active_bin}:" + os.environ.get("PATH", "")}
    env = {k: v for k, v in env.items() if not k.upper().startswith(_HOST_TOOLING_PREFIXES)}
    env["PATH"] = f"{environment.prefix / 'bin'}:" + env.get("PATH", "")
    if active_bin is not None:
        env["PATH"] = f"{active_bin}:" + env.get("PATH", "")
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(toolkit_root) + (":" + existing_pp if existing_pp else "")
    if private_at is not None:
        # Its own folder for each declared private variable (F23), where the author's jail lets it write.
        from auto_research.env import private_variables
        from auto_research.sandbox.runner import private_folders

        env, _ = private_folders(env, private_variables(cfg), at=private_at)
    return env












# ----------------------------------------------------------------------------
# Author seed / feedback messages
# ----------------------------------------------------------------------------


def _initial_message(tool_spec: ToolSpec, structure_context: str, dependencies: Sequence[str] = ()) -> str:
    """The coder's seed: the brief, then, for a link that builds on earlier links, each one's state
    as a fact (user ruling 6, 2026-11-23: a link that did not commit leaves the dependent link as
    briefed), then the local structure context."""
    states = ("## The links this one builds on, as they stand\n" + "\n".join(f"- {line}" for line in dependencies)
              + "\n\n") if dependencies else ""
    return (
        "Author the tool described by this ToolSpec brief into the toolkit, following your "
        "system prompt. Write both halves and the tests, run pytest until green, then stop.\n\n"
        f"## ToolSpec\n```json\n{tool_spec.model_dump_json(indent=2)}\n```\n\n"
        f"{states}## Local structure context\n{structure_context}"
    )


def _restored_note(entry: dict) -> str:
    """The seed-message section for a restored submission: what the tree already holds and the
    feedback it last earned, so the coder continues rather than restarts."""
    pruned = (f"Work the session did after that point is saved as a patch at {entry['pruned']}; read it "
              "and keep what still belongs.") if entry.get("pruned") else ""
    if entry.get("index") is None:
        return "\n".join(["## Restored prior work",
                          "A previous session for this tool was interrupted before its first submission; the "
                          "working tree sits at the base the session started from. " + pruned
                          + " Re-run pytest until green, then stop."]) if pruned else ""
    if entry.get("unapplied"):
        return "\n".join([
            "## Restored prior work",
            f"A previous session for this tool was interrupted after submission {entry.get('index')}. "
            "That submission no longer applies onto the working tree, which sits at the base the "
            f"session started from; the submission is saved as a patch at {entry['unapplied']}. "
            "Read it, bring its work onto the tree, re-run pytest until green, then stop." + (f" {pruned}" if pruned else ""),
        ])
    lines = [
        "## Restored prior work",
        f"A previous session for this tool was interrupted after submission {entry.get('index')}. "
        "The working tree ALREADY CONTAINS that submission's files — inspect them first and "
        "build on them.",
    ]
    if entry.get("gate_passed") is True:
        lines.append("That submission passed the CI pipeline.")
    elif entry.get("gate_passed") is False:
        lines.append("That submission was rejected by the CI pipeline.")
    issues = entry.get("review_issues")
    # Written in a coder-writable folder: only a list of texts is a list of issues.
    issues = [str(i)[:300] for i in issues] if isinstance(issues, list) else []
    if issues:
        lines.append("The independent reviewer's outstanding feedback on it:")
        lines += [f"- {i}" for i in issues]
    if pruned:
        lines.append(pruned)
    lines.append("Address the outstanding feedback, re-run pytest until green, then stop.")
    return "\n".join(lines)


def gate_jobs_line(gate: GateReport) -> str:
    """The pipeline's jobs on one line, each with its status (and a skip's reason), or ``""``."""
    return ("Jobs: " + "; ".join(f"{j.name} {j.status}" + (f" ({j.reason})" if j.status == "skip" else "")
                                 for j in gate.jobs)) if gate.jobs else ""


def _gate_feedback_message(gate: GateReport) -> str:
    failed = [c for c in (*gate.layer_a, *gate.layer_b) if not c.passed]
    detail = "\n".join(f"- {c.name}: {c.detail}" for c in failed) or gate.reason
    # The pipeline's jobs first, each with its status, so the coder sees which ran and which waited.
    if gate.jobs:
        detail = gate_jobs_line(gate) + "\n" + detail
    # When the structural checks fail, the tool's tests are not run yet — warn the coder so a
    # partial "looks done" fix isn't submitted before the remaining feedback can surface.
    tests_not_run = (not gate.layer_b) and any(not c.passed for c in gate.layer_a)
    tail = (
        "\n\nYour tests have not run yet — they run only after the checks above pass, so more "
        "feedback may follow once you fix these."
        if tests_not_run else ""
    )
    return (
        "The CI pipeline rejected your tool. Fix EVERY issue listed below before you resubmit — a "
        "partial fix is rejected again — then re-run pytest in the worktree:\n"
        f"{detail}\n\nNever fabricate data or results; fix the underlying cause rather than "
        f"weakening a check to pass.{tail}"
    )


#: Checks whose failure lies outside the coder's change: the lead acts on them.
_OUTSIDE_THE_CHANGE = ("infrastructure.", "layer_b.validation_data")


def ci_run_text(run: Any) -> str:
    """What the coder's ``run_ci`` returns from a :class:`~auto_research.sandbox.gate.CiTestRun`: the
    verdict of the CI pipeline's test runs on its working tree, each job's status, every failed check
    with its detail (one outside the change marked for the lead), the detail a passing check carries,
    the honest exit and the no-fabrication line the pipeline's feedback ends with."""
    failed = [c for c in run.checks if not c.passed]
    noted = [c for c in run.checks if c.passed and c.detail]
    lines = [("Your change's tests pass in the CI pipeline's test runs." if run.passed else
              "Your change's tests fail in the CI pipeline's test runs."), gate_jobs_line(run)]
    lines += [f"- {c.name} failed" + (" (outside your change: message the lead with it)"
                                      if c.name.startswith(_OUTSIDE_THE_CHANGE) else "") + f": {c.detail}"
              for c in failed]
    lines += [f"- {j.name} job failed: {j.reason}" for j in run.jobs if j.status == "fail" and not failed]
    lines += [f"- {c.name}: {c.detail}" for c in noted]
    if not run.passed:
        lines.append(_CI_RUN_EXIT)
    lines.append(_NO_FABRICATION_LINE)
    return "\n".join(filter(None, lines))


#: The honest exit a failed run_ci gives the coder.
_CI_RUN_EXIT = ("Fix each failed check in your change and run it again. When a check fails for a reason "
                "outside your change (the pipeline's store did not answer, the brief's validation data is "
                "missing, or a test needs a data set this pipeline does not provide), message the lead "
                "with the check and the reason.")
#: The line the CI pipeline's feedback to the coder ends with.
_NO_FABRICATION_LINE = ("Never fabricate data or results; fix the underlying cause rather than weakening a "
                        "check to pass.")


def _review_feedback_message(review: ToolReviewVerdict) -> str:
    issues = "\n".join(f"- {i}" for i in review.issues) or review.rationale
    return (
        "The independent co-lead reviewer REJECTED your tool. Address these and re-run "
        f"pytest:\n{issues}\n\n{review.rationale}"
    )


# ----------------------------------------------------------------------------
# The harness
# ----------------------------------------------------------------------------


class _SessionEnvTools:
    """The attempt's candidate environments (``CandidateEnvs``) as the coder's escalation tools reach
    them: each tool answers ``guard.stop.NOT_RUN`` once its session halted (the run is stopping), and
    runs as the candidates run it otherwise; every other attribute is the candidates' own."""

    def __init__(self, envs: Any, session: Callable[[], Any]) -> None:
        self._envs, self._session = envs, session

    def __getattr__(self, name: str) -> Any:
        return getattr(self._envs, name)

    def _halted(self, tool: str) -> str | None:
        from auto_research.guard.stop import NOT_RUN

        session = self._session()
        return NOT_RUN.format(name=tool) if session is not None and session._halted else None

    async def solve(self, env_id: str, specs: list[str]) -> str:
        return self._halted("env_solve") or await self._envs.solve(env_id, specs)

    async def pin(self, env_id: str, requirements: list[str]) -> str:
        return self._halted("env_pin_wheels") or await self._envs.pin(env_id, requirements)

    async def activate(self, env_id: str | None) -> str:
        return self._halted("cand_env_activate") or await self._envs.activate(env_id)


class AuthoringSession:
    """A live tool-authoring session over one ``ToolSpec``: a connected Sonnet (Claude-SDK)
    coder on a toolkit branch, plus the deterministic gate and provider-decorrelated co-lead
    review exposed as **discrete, separately-callable steps** (§9.3/§9.4).

    :func:`propose_and_pr` drives these primitives in the bounded auto-loop (back-compat for
    tests and any non-lead caller). The analyst lead's authoring ReAct tools
    (``drive_coder``/``submit``/``respond_to_review``) drive the *same* primitives directly, so
    the lead — the plan owner — diagnoses each gate/review verdict itself rather than the run
    terminating. Build via :func:`build_authoring_session`; ``await connect()`` before use and
    ``await aclose()`` in a ``finally``.

    **Bound to a brief (C3).** The lead's chain driver sets ``brief`` (a brief report of the lead's
    turn) after building the session; ``tool_spec`` then reads that brief's current version, so the
    coder (at session start and before each turn, a revision as a diff), the gate and the co-lead
    (at each submission) read what the lead last wrote. Each read is recorded (``spec_reads``,
    ``coder.toolspec.read``); the approving review's version is ``reviewed_spec_sha``, and the
    commit locks the brief. Without a brief (``drive_authoring``, ``propose_and_pr``, the
    benchmarks) the session authors the spec it was built with, as before.
    """

    brief: Any | None = None
    reviewed_spec_sha: str | None = None
    reviewed_patch_id: str | None = None
    reviewed_by: str | None = None
    declared_ci_sha256: str | None = None
    link = ""
    link_branch: str | None = None
    _ci_closed = False  # the coder's CI runs (run_ci), as __init__ sets them
    _halted = False  # the run's stop reached this session (:meth:`halt`)
    _ci_running = 0
    _coder_seen: tuple[str, str] | None = None
    #: The restored submission's state entry, when a prior attempt's work was put back (``__init__``).
    restored_submission: dict | None = None
    #: Whether the coding program was started (its first turn handed to ``start`` or ``reopen``).
    _program_started = False
    #: Why the coding program did not start (:class:`PipelineStartFailed`), or ``None``: the link
    #: then closes as ``start_failed``, an infrastructure fault costing no submission.
    start_failed: str | None = None
    #: The holder's messages that reached no program because it did not start, word for word, in
    #: order: queued while it was starting, or sent after (the holder's notice lists them).
    start_failed_undelivered: tuple[str, ...] = ()

    def __init__(
        self,
        *,
        tool_spec: ToolSpec,
        backend: Any,
        worktree: Path,
        branch: str,
        base_ref: str | None,
        structure_context: str,
        run_gate: GateHook,
        run_review: ReviewHook,
        approve_edit: Callable[..., str],
        direct_branch: str | None,
        toolkit_root: Path,
        worktree_base: Path,
        submit_cap: int = 5,
        debate_cap: int = 3,
        monitor: Any | None = None,
        coder_model: str = "",
        coder_runtime: str | None = None,
        restored_submission: dict | None = None,
        env_tools: Any | None = None,
        target: ToolkitContract,
        link: str = "",
        link_dir: Path | None = None,
        link_branch: str | None = None,
    ) -> None:
        self.tool_spec = tool_spec
        #: The coding link this session works (its folder ``authoring/<toolkit>/<link>/``, row K2), the
        #: branch its worktree is on (``ar/<run>/<link>``; ``None`` for a session built by hand on a
        #: worktree the caller made) and the run it belongs to.
        self.link = link or tool_spec.proposed_tool_name
        self.link_branch = link_branch
        self._link_dir = Path(link_dir) if link_dir is not None else Path(worktree_base)
        from auto_research.sandbox.merge_queue import run_of

        self.run_id = run_of(worktree_base)
        #: The co-lead verdict's binding (``review.bind_review``): the changeset's patch id when it
        #: approved, and its member; the toolkit's declared CI hash once a toolkit declares one (K3).
        self.reviewed_patch_id: str | None = None
        self.reviewed_by: str | None = None
        self.declared_ci_sha256: str | None = None
        #: The toolkit this session authors into (kind B's target: its holder's grant,
        #: ``grant.author_tools: [<toolkit>]``): every gate, CI test run, review and commit judges it.
        self.target = target
        self.spec_reads: list[dict[str, str]] = []
        self._env_tools = env_tools  # the attempt's candidate environments (B3c-3), cleared at close
        # The coder's run_ci: one run at a time, each with a stop (its runner), and the count of runs
        # under way, which the close waits on.
        self._ci_lock = threading.Lock()
        self._ci_runners: set[Any] = set()
        self._ci_closed = False
        self._ci_idle = threading.Condition()
        self._ci_running = 0
        self.worktree = worktree
        self.branch = branch
        self._closed = False  # aclose() is idempotent — the interrupt path may beat the finally
        # The second screen (B1): the coder's in-flight instruction, if any, and what it left.
        self._drive_task: asyncio.Task | None = None
        self._drive_status = "idle"
        self._drive_result: str | None = None
        self._drive_error: str | None = None
        self._init_channel()
        # Lead-driven loop state (§9.3 B-topology): the most recent gate/review/commit, so a
        # caller (the lead's drive_authoring loop) can build the terminal MergeFlowResult from
        # session state; submit_cap bounds the expensive submit_for_review calls.
        self.submit_cap = submit_cap
        self.submits_used = 0
        self.debate_cap = debate_cap  # bounds respond_to_review (lead↔co-lead) turns
        self.debates_used = 0
        self.last_gate: GateReport | None = None
        #: The changeset the co-lead's latest review saw (its files' identities); a commit must
        #: hold exactly it.
        self._reviewed_manifest: dict[str, str] | None = None
        self.last_review: ToolReviewVerdict | None = None
        # The durable record that this session landed a commit, and which one: set by commit(),
        # never cleared, read by `_authoring_result` to build the terminal MergeFlowResult. It
        # deliberately does NOT gate the failure reset — "this session ever committed" and "the
        # work now in the tree is banked" are different questions, and a single latch answering
        # both is what let a rejected tool survive on disk and become callable (F1, 2026-09-09).
        # The reset asks `pending_changes()`; there is no separate boolean, because two fields
        # encoding one fact is how the meanings drifted apart in the first place.
        self.last_commit_sha: str | None = None
        #: Every commit this session landed, oldest first, so the lead is told all of them (C2).
        self.commits: list[str] = []
        #: The patch the failure reset in `aclose` saved the uncommitted work to; None if none.
        self.reset_patch: Path | None = None
        #: True when that reset failed, so the toolkit tree may still hold the work (C2b).
        self.reset_failed = False
        #: True when the tree was reset but saving its patch failed, so the work is gone (C2c).
        self.reset_save_failed = False
        #: What building the last commit's environments came to, for the lead (B3c-4); "" if none.
        self.env_note = ""
        self._backend = backend
        self._base_ref = base_ref
        self._structure_context = structure_context
        self._run_gate = run_gate
        self._run_review = run_review
        self._approve_edit = approve_edit
        self._direct_branch = direct_branch
        self._toolkit_root = toolkit_root
        self._worktree_base = worktree_base
        self._monitor = monitor
        #: The coding pipeline the coder's member selected (its ``runtime``), recorded at ``connect``
        #: (row H1); ``None`` for a session with no member (an injected backend).
        self._coder_runtime = coder_runtime
        self._coder_model = coder_model  # attributes the SDK session's own spend on the cost meter
        # A prior interrupted attempt's latest submission, already applied to the working tree
        # by build_authoring_session; carried so the seed message and the ledger say so.
        self.restored_submission = restored_submission

    #: The states of the earlier links the bound brief's ``depends_on`` names (``react.dependency_states``,
    #: set by the lead's chain driver when it opens the link), or ``None``.
    dependencies: Any = None

    def dependency_states(self) -> list[str]:
        """Each earlier link this link builds on, with its state (``spec1: not committed``)."""
        return list(self.dependencies()) if self.dependencies is not None else []

    def _dependency_kwargs(self) -> dict[str, Any]:
        """The co-lead's view of the same states, passed only when there are some (a review hook
        taking the three positional arguments alone stays valid for a link that builds on none)."""
        states = self.dependency_states()
        return {"dependencies": states} if states else {}

    @property
    def initial_message(self) -> str:
        """The coder's task, the seed turn: the ToolSpec brief + runtime-safe local structure
        context. The pipeline takes it at start (``CodingPipeline.start``), with
        :attr:`restored_note` when a prior attempt's submission was restored (``reopen``)."""
        return _initial_message(self.tool_spec, self._structure_context, self.dependency_states())

    @property
    def restored_note(self) -> str | None:
        """When a prior attempt's submission was restored, the section saying what is already in
        the tree and what feedback it last earned; else ``None``."""
        return _restored_note(self.restored_submission) if self.restored_submission else None

    async def connect(self) -> None:
        """Record the session's start. The coding program itself starts on the first turn, which
        hands it its task (:meth:`_turn`; most coding-agent CLIs take their task at launch)."""
        await _emit(
            self._monitor, "coder.session_start", level=4,
            summary=f"authoring {self.tool_spec.proposed_tool_name} on branch {self.branch}",
            data={"tool_spec_id": self.tool_spec.id, "tool": self.tool_spec.proposed_tool_name,
                  "branch": self.branch, "disposition": self.tool_spec.disposition,
                  # The base the session's tree opened on (row K8): a resume searches the authoring
                  # branch past it for this link's landing when its landing's lines were lost.
                  "base": self._base_ref,
                  # The pipeline the coder's member selected (row H1); absent with no member.
                  **({"runtime": self._coder_runtime} if self._coder_runtime is not None else {}),
                  # What the coder signs in with, by name only (row AUTH): ``login|primary|fallback1``,
                  # ``subscription|api``; absent for a backend that names none.
                  **({"credential": credential.label, "billed": credential.billed}
                     if (credential := getattr(self._backend, "credential", None)) is not None else {})},
        )
        if self.restored_submission:
            await _emit(
                self._monitor, "authoring.snapshot.restored", level=3,
                summary=(
                    f"restored submission {self.restored_submission.get('index')} of "
                    f"{self.tool_spec.proposed_tool_name} into the working tree"
                ),
                data={"tool": self.tool_spec.proposed_tool_name,
                      "restored_from": self.restored_submission},
            )

    async def drive(self, message: str) -> str:
        """Send one instruction to the warm coder session and drain its response (L0 inside).

        Which author harness answers is the backend's business (``coder.backend``); this flow is
        defined over the working tree, so the gate, the review and the commit are identical
        whichever one it is.

        **Blocking.** :meth:`start_drive` is the non-blocking form the lead uses (B1) — this one
        remains because ``drive_authoring`` and the seed call still want to wait.
        """
        return await self._turn(message)

    async def _turn(self, message: str, version: tuple[str, str] | None = None) -> str:
        """One coder turn on ``message``. The first starts the coding program on it, its task
        (``start``; ``reopen`` with :attr:`restored_note` when a submission was restored); later
        turns ``send``. A program that cannot be brought up raises :class:`PipelineStartFailed`,
        recorded once (``coder.start_failed``), and every later turn raises it again."""
        if self._halted:  # a turn after the run's stop: its caller ends as a stop ends it
            raise asyncio.CancelledError("the run is stopping")
        if self.start_failed is not None:
            self.start_failed_undelivered += (message,)
            raise PipelineStartFailed(self.start_failed)
        refreshed = await self._refresh_onto_tip()
        if refreshed:
            message = f"{refreshed}\n\n{message}"
        instruction = await self._coder_instruction(message, version)
        if self._program_started:
            return await self._backend.send(instruction)
        self._program_started = True
        note = self.restored_note
        try:
            if note:
                return await self._backend.reopen(instruction, note)
            return await self._backend.start(instruction)
        except PipelineStartFailed as exc:
            self.start_failed = str(exc) or type(exc).__name__
            await _emit(
                self._monitor, "coder.start_failed", level=2,
                summary=f"the coding program for {self.tool_spec.proposed_tool_name} did not start",
                data={"tool": self.tool_spec.proposed_tool_name, "cause": "start_failed",
                      "error": self.start_failed},
            )
            raise

    async def _refresh_onto_tip(self) -> str:
        """At a coder turn's start (row K7; ruling 2026-11-29): when the toolkit's authoring branch
        gained a landing since this session's base, the link's tree is moved onto the new tip with its
        change re-applied (``merge_queue.rebase_change``, 3-way), so a link released after the one it
        waited for sees that tool. A conflict stays in the tree, marked, for the coder to resolve: no
        credit and no submission is spent. Returns what the coder reads first ("" when nothing moved);
        a verdict over the old tree no longer stands. A session on no authoring branch moves nothing."""
        if self._direct_branch is None or self._base_ref is None or self.link_branch is None:
            return ""
        from auto_research.sandbox.merge_queue import branch_tip, rebase_change

        head = await asyncio.to_thread(branch_tip, Path(self._toolkit_root), self._direct_branch)
        base = self._base_ref
        if head == base:
            return ""
        saved = Path(self._link_dir) / f"refresh_{head[:10]}.patch"
        moved = await asyncio.to_thread(rebase_change, self.worktree, base, head, save_to=saved)
        self.moved_to(head)
        self.last_gate = self.last_review = None
        self._reviewed_manifest = self.reviewed_patch_id = None
        await _emit(
            self._monitor, "coder.refreshed", level=4,
            summary=f"{self.link}: the tree moved {base[:10]} → {head[:10]} at the coder's turn"
                    + ("; re-applied cleanly" if moved.clean else
                       f"; {len(moved.conflicts) + len(moved.rejected)} file(s) to resolve"),
            data={"toolkit": self.target.name, "link": self.link, "from": base, "to": head,
                  "conflicts": moved.conflicts, "rejected": moved.rejected,
                  "patch": str(moved.patch) if moved.patch else None},
        )
        saved_text = f" Your change as it stood is saved at {moved.patch}." if moved.patch else ""
        if moved.clean:
            return (f"The authoring branch moved to {head[:10]} since your last turn: another tool landed. "
                    "Your working tree now sits on that commit with your change re-applied cleanly, so "
                    f"the landed code is there for you to use.{saved_text}")
        parts = []
        if moved.conflicts:
            parts.append(f"these files hold conflict markers: {', '.join(moved.conflicts[:20])}")
        if moved.rejected:
            parts.append("these parts of your change could not be applied and are kept as rejected hunks "
                         f"(a .rej file beside its file, where git could write one): {', '.join(moved.rejected[:20])}")
        return (f"The authoring branch moved to {head[:10]} since your last turn: another tool landed. Your "
                "working tree now sits on that commit with your change re-applied where it applied; "
                + "; ".join(parts) + f".{saved_text} Bring every part of your change onto the new base so "
                "both the landed code and your tool work, delete any .rej file once its hunk is applied, "
                "and re-run pytest until green. No credit or review submission is spent on this.")

    @property
    def tool_spec(self) -> ToolSpec:
        """What this session authors: its bound brief's current version (C3), else the spec it was
        built with."""
        brief = self.brief
        return brief.value if brief is not None else self._tool_spec

    @tool_spec.setter
    def tool_spec(self, value: ToolSpec) -> None:
        self._tool_spec = value

    async def _brief_read(self, by: str, sha: str | None = None) -> None:
        """Record that ``by`` (coder, gate, co-lead) read the bound brief: version ``sha``, else the
        current one."""
        brief = self.brief
        if brief is None:
            return
        sha = sha or brief.sha256
        self.__dict__.setdefault("spec_reads", []).append({"by": by, "sha256": sha})
        await _emit(
            self._monitor, "coder.toolspec.read", level=6,
            summary=f"{by} read brief {brief.id} version {sha[:8]}",
            data={"by": by, "brief": brief.id, "sha256": sha},
        )

    def _brief_version(self) -> tuple[str, str] | None:
        """The bound brief's current version and document, as an instruction composed now reads it."""
        brief = self.brief
        return None if brief is None else (brief.sha256, brief.document())

    async def _coder_instruction(self, message: str, version: tuple[str, str] | None = None) -> str:
        """The instruction a coder turn receives: led by the brief's revision as a diff when the
        lead changed the brief since the coder last read it (C3). ``version`` is the brief as it
        stood when the instruction was composed (the seed's), else the current one."""
        brief = self.brief
        if brief is None:
            return message
        sha, document = version or self._brief_version()
        seen, self._coder_seen = self._coder_seen, (sha, document)
        if seen is not None and seen[0] == sha:
            return message
        await self._brief_read("coder", sha)
        if seen is None:
            return message  # the seed: the brief itself is in it
        diff = "\n".join(difflib.unified_diff(
            seen[1].splitlines(), document.splitlines(),
            f"brief {brief.id} version {seen[0][:8]}", f"brief {brief.id} version {sha[:8]}",
            lineterm="",
        ))
        return (
            f"The lead revised your brief {brief.id}; it is now version {sha[:8]}. The change:\n"
            f"{diff}\n\n{message}"
        )

    # ── the second screen: the coder runs BESIDE the lead (B1) ────────────────
    #
    # `drive` blocks for as long as the coder works, which for a real link is minutes. The lead
    # spent that time doing nothing, and the loop it was in could not be re-entered. `start_drive`
    # hands the instruction over and returns at once; the lead keeps investigating, and parks in
    # `wait_for_event` (the lead's `wait_coder`) when it has nothing else to do. `submit_for_review`
    # stays BLOCKING by ruling — the gate runs pytest twice through a blocking `subprocess.run`,
    # and the CI framing says you wait for the ticket.

    def _init_channel(self) -> None:
        """State for the lead<->coder channel: the wake event a blocking wait parks on, messages
        queued for the coder's next turn, and the clocks a wait reports.

        Separate from ``__init__`` so a test double built with ``object.__new__`` gets the same
        state from the same line production runs.
        """
        # Set whenever there is something the lead should hear: a coder turn ended, the coder
        # asked a question, a drive failed. A waiter clears it before it parks.
        self._wake = asyncio.Event()
        # Messages for the coder's NEXT turn. Queued by default rather than steered into the
        # running one: slot 6 (2026-09-15) steered its coder 47 times mid-turn, as a way of
        # staying busy while it could not wait.
        self._queued: list[str] = []
        # True from the coder's `message(to="lead")` until something reaches it, so the lead's reply is
        # delivered inside the running turn however it is sent — the coder may be waiting on it.
        self._question_open = False
        # The lead's steer event on RunControl (see `watch_steers`), or None when unattended.
        self._steer_event: asyncio.Event | None = None
        self._drive_started_at: float | None = None

    def watch_steers(self, event: asyncio.Event | None) -> None:
        """Wake a pending :meth:`wait_for_event` when a human steer for the lead arrives.

        The wait only returns; the steer itself is still delivered by the lead's loop at its next
        safe boundary (the A2 hold rule), so this adds no injection site.
        """
        self._steer_event = event

    async def send(self, message: str, *, mid_turn: bool = False) -> str:
        """Say one thing to the coder, whatever state it is in — the ONE lead->coder path.

        Picks the primitive from the coder's state rather than making the lead pick. An idle
        coder is given a new turn. A working coder has the message **queued** for its next turn,
        unless ``mid_turn`` is set or the coder has an open question, in which case it is
        *steered* into the turn it is running (an answer must reach a coder that may be waiting
        on it). The queued-by-default split is Codex's: a queued follow-up is delivered at the
        next boundary, and redirecting a running turn is a separate, explicit act.

        Returns ``"started"`` | ``"queued"`` | ``"steered"`` | ``"answered"`` — what the tool
        reports back — or ``"not_run"`` once the session halted (:meth:`halt`): nothing is said.
        """
        if self._halted:
            return "not_run"
        if self.drive_status == "working":
            if mid_turn or self._question_open:
                answered = self._question_open
                steered = await self._backend.steer(message)
                if steered:
                    self._question_open = False
                    return "answered" if answered else "steered"
                # The turn ended between the check and the steer. Falling through is right: the
                # message still needs delivering, and the coder is now between turns.
            if self.drive_status == "working":
                self._queued.append(message)
                await _emit(
                    self._monitor, "coder.queued", level=5,
                    summary=f"queued for the coder's next turn: {_cap_text(message, 60)}",
                    data={"text": message, "queued": len(self._queued)},
                )
                return "queued"
        if not self._program_started and self.start_failed is None:
            # A link reopened at a resume whose program has not started yet (row K8): its first turn
            # is its task, whatever reaches it first.
            message = f"{self.initial_message}\n\n{message}"
        self.start_drive(message)
        return "started"

    def mark_question_open(self) -> None:
        """The coder asked the lead something (its text is in the lead's inbox, E12): the lead's
        next ``drive_coder`` is delivered inside the running turn, since it is most likely the
        answer, and a lead parked in :meth:`wait_for_event` wakes."""
        self._question_open = True
        self._wake.set()

    def start_drive(self, message: str) -> None:
        """Send one instruction and return immediately; the coder answers in the background.

        One drive at a time: a second instruction while the coder is working would interleave two
        conversations on one warm session, which no harness defines. The caller is told rather
        than silently queued — :meth:`send` is the path that queues.
        """
        if self._halted:  # the run is stopping (:meth:`halt`): no turn starts, nothing is recorded
            return
        if self._drive_task is not None and not self._drive_task.done():
            raise RuntimeError("the coder is already working on an instruction")
        self._drive_status = "working"
        self._question_open = False
        self._drive_started_at = time.monotonic()
        # The brief as the instruction was composed (C3): a seed built from it carries it, even
        # when the lead revises the brief before the task first runs.
        self._drive_task = asyncio.create_task(
            self._drive_in_background(message, self._brief_version())
        )

    async def _drive_in_background(
        self, message: str, version: tuple[str, str] | None = None
    ) -> str:
        """The background half of :meth:`start_drive`.

        Runs the instruction, then any messages queued meanwhile as the NEXT turn, in the same
        task — so the coder stays ``working`` across the handover and a second task never
        exists. Each finished turn's narration is kept unread and wakes the lead's wait.

        Cost attribution needs nothing special: the meter is a ``ContextVar`` and a task created
        here inherits the context that created it, so the coder's spend lands in the run total
        exactly as it did when the drive blocked (B7).
        """
        while True:
            try:
                text = await self._turn(message, version)
                version = None  # a queued turn reads the brief as it stands when it starts
            except asyncio.CancelledError:
                self._drive_status = "cancelled"
                self._queued = []
                raise
            except PipelineStartFailed as exc:
                # The program never came up (an infrastructure fault, not the coder's): the holder
                # is told so at its next wait or submit, which closes the link as `start_failed`.
                self._drive_status = "stopped"
                self._drive_error = f"the coding program did not start: {exc}"
                self._drive_result = f"[harness error] the coding program did not start: {exc}"
                self.start_failed_undelivered += tuple(self._queued)  # listed to the holder
                self._queued = []
                self._wake.set()
                return self._drive_result
            except Exception as exc:  # noqa: BLE001 — a dead coder is a result, not a crash
                # Never let a backend failure escape into the event loop as an unretrieved
                # exception: the lead has to be TOLD the coder died. A Claude-harness session
                # whose credential ran out returned its billing text with `is_error` discarded on
                # 2026-09-09, and the lead spent three drives steering a corpse at $0.
                self._drive_status = "stopped"
                self._drive_error = repr(exc)
                self._drive_result = f"[harness error] the coder turn failed: {exc}"
                self._queued = []
                self._wake.set()
                return self._drive_result
            self._drive_result = text if self._drive_result is None else (
                f"{self._drive_result}\n\n--- next turn ---\n\n{text}"
            )
            self._wake.set()
            if not self._queued:
                break
            message = "\n\n".join(self._queued)
            delivered, self._queued = len(self._queued), []
            self._question_open = False
            self._drive_started_at = time.monotonic()
            await _emit(
                self._monitor, "coder.queued.delivered", level=5,
                summary=f"started the coder's next turn on {delivered} queued message(s)",
                data={"delivered": delivered},
            )
        self._drive_status = "stopped"
        return text

    # ── the blocking wait (replaces polling) ─────────────────────────────────

    def _ready_reason(self) -> str | None:
        """What a wait would return right now, or None when there is nothing yet."""
        if self._drive_error is not None:
            return "failed"
        if self._drive_result is not None:
            return "turn_ended"
        if self._steer_event is not None and self._steer_event.is_set():
            return "steer"
        if self.drive_status != "working":
            return "idle"
        return None

    async def wait_for_event(self, timeout_s: float) -> str:
        """Park until there is something for the lead, or ``timeout_s`` passes.

        Returns ``"turn_ended"`` (narration unread), ``"failed"``, ``"steer"`` (a message reached
        the lead's inbox — a human's, another seat's, or the coder's own question, E12), ``"idle"``
        (nothing is running and nothing is unread) or ``"timeout"``. Returns at once when
        something is already waiting. Consumes nothing: the caller reads what it needs with
        :meth:`take_drive_result`, and the inbox is drained by the lead's loop.

        A cancel (``/stop``) propagates out of the awaited event as it does from any await.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + max(0.0, timeout_s)
        reason: str | None = None
        while True:
            reason = self._ready_reason()
            if reason is not None:
                break
            remaining = deadline - loop.time()
            if remaining <= 0:
                reason = "timeout"
                break
            self._wake.clear()
            waiters = [asyncio.ensure_future(self._wake.wait())]
            if self._steer_event is not None:
                waiters.append(asyncio.ensure_future(self._steer_event.wait()))
            try:
                await asyncio.wait(waiters, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in waiters:
                    waiter.cancel()
        await _emit(
            self._monitor, "coder.wait", level=5,
            summary=f"lead waited {loop.time() - started:.0f}s → {reason}",
            data={"reason": reason, "waited_s": round(loop.time() - started, 1),
                  "timeout_s": timeout_s, "drive_status": self.drive_status},
        )
        return reason

    def current_instruction_elapsed_s(self) -> float | None:
        """Seconds the coder has spent on the turn it is running now; None when it is not."""
        if self.drive_status != "working" or self._drive_started_at is None:
            return None
        return time.monotonic() - self._drive_started_at

    def has_unread_result(self) -> bool:
        """Whether a finished turn's narration (or a failure) is waiting to be read."""
        return self._drive_result is not None or self._drive_error is not None

    @property
    def drive_failed(self) -> bool:
        """Whether the unread result is the background drive's failure (read-only; consumed with
        the result by :meth:`take_drive_result`)."""
        return self._drive_error is not None

    @property
    def drive_status(self) -> str:
        """``idle`` | ``working`` | ``stopped`` | ``cancelled`` — what the coder is doing now."""
        if self._drive_task is None:
            return "idle"
        if not self._drive_task.done():
            return "working"
        return self._drive_status

    def take_drive_result(self) -> tuple[str | None, str | None]:
        """The finished drive's ``(text, error)``, consumed once so it is reported once."""
        text, error = self._drive_result, self._drive_error
        self._drive_result = self._drive_error = None
        return text, error

    async def _cancel_drive(self) -> None:
        """Cancel the background drive and AWAIT it, before anything else tears down.

        Ordering is the point (B2). `aclose` disconnects the backend and may reset the worktree;
        a drive still in flight would be writing into that tree while it is being repaired, and
        `RunControl.interrupt` cancels only the registered run task — an unowned task created
        here is not in that set. So it is cancelled and awaited first, explicitly.
        """
        task = self._drive_task
        self._drive_task = None
        if task is None or task.done():
            return
        task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await task

    def pending_changes(self) -> bool:
        """Whether the tree holds work this attempt has not yet landed.

        False right after :meth:`commit` (the tree is clean and HEAD *is* the base ref), and
        True again as soon as the coder edits something. Read by ``execute_submit`` so a submit
        with nothing new is answered rather than executed: the gate would scan an empty
        changeset and ``approve_edit`` would then run ``git commit`` with nothing staged, which
        exits non-zero and raises out of the tool call — an [F6] run-killer, since ``_react``
        does not catch tool exceptions.

        Best-effort: a git failure reports True, so an unreadable tree falls through to the
        gate (which reports its own verdict) instead of silently refusing a real submission.
        """
        if getattr(self, "_tree_removed", False):
            return False  # the session's worktree went with its close: no tree holds its work
        _restore_owner_access(self.worktree)  # a FIFO would hang the status below
        try:
            if _git_in(self.worktree, "status", "--porcelain").strip():
                return True
            if self._base_ref is None:
                return True
            return _git_in(self.worktree, "rev-parse", "HEAD").strip() != self._base_ref
        except RuntimeError:
            return True

    async def run_gate_step(self) -> GateReport:
        """Run the deterministic gate over the current tree (§9.4). First applies the §9.9
        backstop: if the coder slipped in a commit (HEAD moved off this attempt's base), undo it
        with ``reset --mixed`` so its work returns to the working tree and the scans see it. The
        gate is domain-blind and mechanical — a lead can only *satisfy* it (via :meth:`drive`),
        never argue it.

        A halted session (:meth:`halt`, the run's stop) runs no gate, and a gate its halt stops ends
        with no verdict: either way ``last_gate`` holds a failing report (``reason`` "the run is
        stopping"), ``gate.stopped`` is recorded, neither ``gate.result`` nor the submission's
        checkpoint record is written, and the call ends as the stop's cancel ends it (``CancelledError``,
        :meth:`_gate_stopped`), so the caller answers nothing and charges nothing."""
        if self._halted:
            return await self._gate_stopped()
        await _emit(self._monitor, "gate.start", level=5, summary="deterministic gate running")
        # Owner access everywhere and no FIFO/socket/device in the tree before git walks it.
        await asyncio.to_thread(_restore_owner_access, self.worktree)
        # Always, not only when HEAD moved: anything already staged in the index would be
        # committed whole while the gate and the review read the work tree (B3c-1 review: a
        # staged edit passed unscanned, a staged rename deleted a protected file). After this
        # only unstaged edits, deletions and new files remain. A reset that fails is the gate's
        # failure, never a silent pass over a tree it could not settle.
        try:
            head = _git_in(self.worktree, "rev-parse", "HEAD").strip()
        except (RuntimeError, OSError):
            head = None  # not a repository (a test double): nothing is staged, nothing to settle
        try:
            if head is not None or self._base_ref is not None:
                _git_in(self.worktree, "reset", "--mixed", "-q", self._base_ref or "HEAD")
        except RuntimeError as exc:
            g = GateReport(passed=False, reason=f"the worktree could not be unstaged before the CI pipeline: {exc}")
            self.last_gate = g
            await _emit(self._monitor, "gate.result", level=4, summary="gate rejected",
                        data={"passed": False, "failing_checks": ["unstage"], "reason": g.reason})
            return g
        if self._base_ref is not None:
            if head != self._base_ref:
                await _emit(
                    self._monitor, "coder.committed", level=4,
                    summary="coder ran git itself — auto-reverted the commit to uncommitted changes",
                    data={"head_was": head, "base_ref": self._base_ref},
                )
        # THE CHECKPOINT: persist this submission before anything scans it, so a crash anywhere
        # downstream (the gate, a review-provider failure, a kill) costs a resume the review at
        # most, never the authoring. Best-effort — a snapshot failure must never block a submit.
        if self._base_ref is not None:
            try:
                entry = save_submission_snapshot(
                    self.worktree, getattr(self, "_link_dir", self._worktree_base), self.tool_spec,
                    base_ref=self._base_ref, branch=self.branch,
                )
                if entry is not None:
                    await _emit(
                        self._monitor, "authoring.snapshot.saved", level=5,
                        summary=f"submission {entry['index']} of "
                                f"{self.tool_spec.proposed_tool_name} checkpointed",
                        data={"tool": self.tool_spec.proposed_tool_name, "index": entry["index"],
                              # The base the patch was taken at (row K8): a resume reopens the link there.
                              "base": self._base_ref},
                    )
            except Exception as exc:  # noqa: BLE001 — the submit matters more than its snapshot
                await _emit(
                    self._monitor, "authoring.snapshot.error", level=4,
                    summary=f"submission snapshot failed: {type(exc).__name__}: {exc}",
                    data={"error": repr(exc)},
                )
        await self._brief_read("gate")
        from auto_research.sandbox.gate import CiStopped

        try:
            g = await self._run_gate(self.worktree, self.tool_spec)
        except CiStopped:
            return await self._gate_stopped()
        except (OSError, ValueError, subprocess.SubprocessError, RecursionError, MemoryError) as exc:
            # An unreadable file or a failed git call is the gate's failure, reported to the lead,
            # never an exception that ends the authoring (§9.3.8).
            g = GateReport(passed=False, reason=f"the CI pipeline could not read the changeset: {type(exc).__name__}: {exc}")
        if self._halted:  # halted while an injected gate ran: its verdict is not recorded
            return await self._gate_stopped()
        failed = [f"[{c.layer}] {c.name}" for c in (*g.layer_a, *g.layer_b) if not c.passed]
        await _emit(
            self._monitor, "gate.result", level=4,
            summary=f"gate {'passed' if g.passed else 'rejected'}",
            data={"passed": g.passed, "failing_checks": failed, "report_hash": g.report_hash,
                  "reason": g.reason, "jobs": {j.name: j.status for j in g.jobs}},
        )
        self.last_gate = g
        if self._base_ref is not None:
            failed = [f"[{c.layer}] {c.name}" for c in (*g.layer_a, *g.layer_b) if not c.passed]
            _update_last_submission(
                getattr(self, "_link_dir", self._worktree_base), self.tool_spec.proposed_tool_name,
                gate_passed=g.passed, gate_failing_checks=failed,
            )
        return g

    async def _gate_stopped(self) -> NoReturn:
        """The gate a halt stopped, or did not let start (:meth:`run_gate_step`): a failing report on
        ``last_gate``, no verdict, then the caller's call ends as the stop's cancel ends it: it holds at
        the run's stop (``guard.stop.StopGate.hold``: the stop's steps end, then the run task's cancel
        lands) and raises ``CancelledError``, so a submission in flight is neither answered nor charged
        (§9.7 Resume)."""
        g = GateReport(passed=False, reason="the CI pipeline was stopped before it finished: the run is stopping")
        self.last_gate = g
        await _emit(self._monitor, "gate.stopped", level=4, summary="gate stopped: the run is stopping",
                    data={"reason": g.reason})
        await self._stop_gate.hold()
        raise asyncio.CancelledError("the run is stopping")  # a halt whose control requested no stop

    async def gate_stage(self) -> GateReport:
        """The gate stage of a submission (user ruling 2026-12-17): :meth:`run_gate_step`, run again on
        the same tree while its report could not judge the change for a passing cause outside it
        (``GateReport.infrastructure == "passing"``), up to ``tool_author_stage_retries``. Returns the
        last report: passed, failing, ``"recurring"`` (never retried) or ``"passing"`` (retries spent).
        Each retry is a ``pipeline.stage.retry`` line, written before its wait."""
        from tenacity import retry_if_result

        return await self._stage(
            "gate", self.run_gate_step,
            retry_if_result(lambda g: not g.passed and g.infrastructure == "passing"),
            lambda state: infrastructure_cause(state.outcome.result()),
            spent=lambda state: state.outcome.result(),
        )

    async def review_stage(self, gate: GateReport, *, lead_rebuttal: str | None = None) -> ToolReviewVerdict:
        """The review stage of a submission (user ruling 2026-12-17): :meth:`run_review_step`, started
        again as a fresh review turn over the same tree, the same ``gate`` report and, on a rebuttal, the
        same ``lead_rebuttal`` and prior verdict, while the co-lead fails for a passing cause
        (``review.review_failure``), up to ``tool_author_stage_retries``. Returns the verdict; raises the
        last failure once the retries are spent, and anything else (an account-wide failure, an
        unreadable tree, a fault of ours, a cancel) at once. A session the run's stop halted starts no
        further review: its call ends as the stop's cancel ends it."""
        from tenacity import retry_if_exception

        from auto_research.sandbox.review import review_failure

        tries = 0

        async def review() -> ToolReviewVerdict:
            nonlocal tries
            tries += 1
            if tries > 1 and self._halted:
                stop = getattr(self, "_stop_gate", None)
                if stop is not None:
                    await stop.hold()
                raise asyncio.CancelledError("the run is stopping")
            return await self.run_review_step(gate, lead_rebuttal=lead_rebuttal)

        def passing(exc: BaseException) -> bool:
            failure = review_failure(exc)
            return failure is not None and failure.passing

        return await self._stage("review", review, retry_if_exception(passing),
                                 lambda state: review_failure(state.outcome.exception()).what)

    async def _stage(self, stage: str, attempt: Callable[[], Awaitable[Any]], retry: Any,
                     cause: Callable[[Any], str], *, spent: Callable[[Any], Any] | None = None) -> Any:
        """Run ``attempt`` under tenacity's ``AsyncRetrying`` (tenacity 9.1: ``stop_after_attempt``,
        ``wait_exponential``, ``before_sleep``, ``reraise``, ``retry_error_callback``; see
        https://tenacity.readthedocs.io/en/latest/api.html): retried while ``retry`` says so, up to
        ``tool_author_stage_retries``, the wait ``wait_s`` doubling per retry, slept by tenacity's own
        sleep (every path that halts a session also cancels the holder's task, the run's ``/stop`` after
        its stop steps and a parent's stop the subtree's tasks, so that cancel ends a wait under way).
        Before each wait one ``pipeline.stage.retry`` line names the stage, the attempt
        that failed, its ``cause`` and the wait. Spent: ``spent`` of the last attempt, else its exception
        re-raised. A ``CancelledError`` passes untouched (``retry`` never asks for it)."""
        from tenacity import AsyncRetrying, stop_after_attempt, wait_exponential

        retries, wait_s = stage_retries()

        async def record(state: Any) -> None:
            why = cause(state)
            await _emit(self._monitor, STAGE_RETRY_EVENT, level=4,
                        summary=f"{self.link}: the {stage} stage runs again ({why})",
                        data={"toolkit": self.target.name, "link": self.link, "stage": stage,
                              "attempt": state.attempt_number, "cause": why, "wait_s": state.upcoming_sleep})

        retrying = AsyncRetrying(
            stop=stop_after_attempt(retries + 1), wait=wait_exponential(multiplier=wait_s), retry=retry,
            before_sleep=record, reraise=True, retry_error_callback=spent)
        return await retrying(attempt)

    @contextmanager
    def _runner(self):
        """A runner (``env_build.StoppableRunner``) the session's stop reaches: held among its CI runs'
        runners while the block runs, stopped at once when the session is already halted or closed."""
        from auto_research.sandbox.env_build import StoppableRunner

        runner = StoppableRunner()
        self._ci_runners.add(runner)
        if self._ci_closed:
            runner.stop()
        try:
            yield runner
        finally:
            self._ci_runners.discard(runner)

    async def run_ci(self) -> str:
        """The coder's ``run_ci`` escalation tool ([F33], [H13]): the CI pipeline's ``tests`` and
        ``regression`` jobs with every check their runs compute (``gate.run_tests_job``, the code a
        submission's gate runs) on the bound brief's current version, over the working tree as it
        stands, returned as text to the coder (:func:`ci_run_text`). No scan, no structural and no
        change-scope check runs here.

        A dry run: it costs no submission, saves no snapshot, leaves ``last_gate`` and git alone,
        and mints no receipt (the coder's navigation). It runs in a thread with its own event loop,
        so the runtime (the lead's loop, ``/stop``) keeps answering while the tests run; runs are
        serialised. Each run has a stop (an ``env_build.StoppableRunner``), set when its caller is
        cancelled and by :meth:`aclose`: a queued run then runs nothing, a running one's pytest runs are
        killed and its environment build ends through the gate's own cancel handler. Every run ends
        with a ``coder.ci.result`` row: ``passed``, ``failed``, ``stopped`` or ``error``."""
        from auto_research.guard.stop import NOT_RUN
        from auto_research.sandbox import gate
        from auto_research.sandbox.env_build import StoppableRunner

        if self._halted:  # the run is stopping (:meth:`halt`): nothing starts, nothing is recorded
            return NOT_RUN.format(name="run_ci")
        spec = self.tool_spec
        runner = StoppableRunner()
        self._ci_runners.add(runner)
        if self._ci_closed:
            runner.stop()

        def _locked() -> Any:
            with self._ci_lock:
                if runner.stopped:
                    return None
                with self._ci_idle:
                    self._ci_running += 1
                try:
                    return asyncio.run(gate.run_tests_job(self.worktree, spec, runner=runner,
                                                          target=self.target))
                finally:
                    with self._ci_idle:
                        self._ci_running -= 1
                        self._ci_idle.notify_all()

        run, outcome, error = None, "error", ""
        try:
            await self._brief_read("coder_ci")
            if self._halted:  # halted while the brief was read: nothing starts, nothing is recorded
                outcome = "not_run"
                return NOT_RUN.format(name="run_ci")
            await _emit(self._monitor, "coder.ci.start", level=5, summary="coder runs the CI pipeline's tests")
            run = await asyncio.to_thread(_locked)
            outcome = "stopped" if run is None else "passed" if run.passed else "failed"
        except asyncio.CancelledError:
            runner.stop()
            outcome = "stopped"
            raise
        except gate.CiStopped:
            outcome = "stopped"
        except Exception as exc:  # noqa: BLE001 — told to the coder and recorded, never a silent end
            error = f"{type(exc).__name__}: {str(exc)[-800:]}"
        finally:
            self._ci_runners.discard(runner)
            if outcome != "not_run":
                await _emit(
                    self._monitor, "coder.ci.result", level=5, summary=f"coder's CI tests run {outcome}",
                    data={"outcome": outcome, "passed": outcome == "passed", "error": error,
                          "jobs": {j.name: j.status for j in run.jobs} if run is not None else {},
                          "failing_checks": [c.name for c in run.checks if not c.passed] if run is not None else []},
                )
        if outcome == "stopped":
            return "The CI pipeline's test runs stopped before they finished: the session is closing."
        if outcome == "error":
            return (f"The CI pipeline's test runs could not finish: {error}. Message the lead with this text. "
                    + _NO_FABRICATION_LINE)
        return ci_run_text(run)

    def halt(self, control: Any) -> None:
        """The run's stop reached this session (``RunControl.request_stop``, ``fail``; ``control`` the
        run's ``RunControl``, whose stop a gate the halt ends holds at, :meth:`_gate_stopped`): from now
        on the coder starts nothing. Synchronous, idempotent and never raising, so the stop calls it before its
        first await. Every CI run of the coder's is stopped (one under way ends "stopped", its pytest
        killed; a queued one runs nothing), its candidate-environment tools are closed (a solve or
        build under way is killed), and from then on ``run_ci`` and the environment tools answer
        ``guard.stop.NOT_RUN`` and record no ``coder.ci.start``. The coder's program is interrupted
        (``CodingPipeline.interrupt``, started eagerly so it reads the turn in flight inside this call,
        never awaited: its turn in flight ends, so it makes no further model request), then its drive
        is cancelled. The disconnect, the tree's reset and the patch stay with :meth:`aclose`, in the
        run's teardown."""
        if self._halted:
            return
        self._halted = True
        try:
            from auto_research.guard.stop import StopGate

            self._stop_gate = StopGate(control)
            self._ci_closed = True
            for runner in list(getattr(self, "_ci_runners", ())):
                runner.stop()
            if getattr(self, "_env_tools", None) is not None:
                self._env_tools.close()
            # The interrupt's task starts eagerly (``eager_start``, Python 3.12): its first step, the
            # backend reading the turn in flight, runs here, inside halt, before the drive's cancel is
            # sent. A lazily scheduled task would run after a drive wake-up already queued on the loop
            # (the coder's reply just arrived), whose cancel ends the turn on our side and so leaves the
            # interrupt nothing to read.
            loop = asyncio.get_running_loop()  # bound first: no loop, no coroutine left unawaited
            self._interrupting = asyncio.Task(self._interrupt_coder(), loop=loop, eager_start=True)
            task = getattr(self, "_drive_task", None)
            if task is not None and not task.done():
                task.cancel()
        except Exception:  # noqa: BLE001 — a stop is not defeated by what it stops; told, never raised
            logging.getLogger(__name__).exception("halting the coding session %s failed", self.link)

    async def _interrupt_coder(self) -> None:
        """:meth:`halt`'s interrupt of the coder's program; a failure is recorded, never raised."""
        try:
            await self._backend.interrupt()
        except Exception as exc:  # noqa: BLE001 — the teardown's disconnect still ends the program
            await _emit(self._monitor, "coder.interrupt.error", level=4,
                        summary=f"coder interrupt failed: {type(exc).__name__}: {exc}",
                        data={"error": repr(exc)})

    async def _stop_ci(self, wait_s: float = 60.0) -> None:
        """Stop every coder CI run (queued ones run nothing) and wait, up to ``wait_s``, for the one
        under way to end, so no run outlives the close."""
        self._ci_closed = True
        for runner in list(getattr(self, "_ci_runners", ())):
            runner.stop()
        if getattr(self, "_ci_idle", None) is None:
            return

        def _idle() -> None:
            with self._ci_idle:
                self._ci_idle.wait_for(lambda: self._ci_running == 0, timeout=wait_s)

        await asyncio.to_thread(_idle)

    async def run_review_step(
        self, gate: GateReport, *, lead_rebuttal: str | None = None
    ) -> ToolReviewVerdict:
        """Run the provider-decorrelated co-lead review over the diff + gate result (§9.3 step 4).
        The review is *debatable* (unlike the gate): when ``lead_rebuttal`` is set the co-lead
        **reconsiders** its prior verdict (``self.last_review``) in light of the lead's argument
        (the §9.3 debate) — but ``commit ⇔ gate-pass ∧ review-pass`` holds; the lead persuades,
        never overrides.

        The verdict is bound to the change it judged (``review.bind_review``, row K2): the changeset's
        manifest, which the commit must hold exactly, and its patch id against the base, which a
        landing onto a moved base compares (:mod:`~auto_research.sandbox.merge_queue`)."""
        from auto_research.sandbox.review import bind_review

        # As at the gate's entry: owner access, no FIFO/socket/device or nested repository before
        # git walks the tree (a rebuttal review had run on an unswept tree, B3c-1 review 23).
        await asyncio.to_thread(_restore_owner_access, self.worktree)
        # Read before the co-lead sees the tree, bound only once its verdict is in: a review that
        # raises leaves no earlier verdict bound to this tree.
        binding = await asyncio.to_thread(bind_review, self.worktree, self._base_ref, self.target)
        await self._brief_read("co-lead")
        if self.brief is not None:
            self.reviewed_spec_sha = self.brief.sha256
        if lead_rebuttal is not None:
            # Debate turn: the co-lead reconsiders its prior verdict given the lead's argument.
            # Only this path needs the extended hook kwargs, so the plain auto-loop / submit path
            # stays compatible with a 3-arg injected review hook (tests, non-lead callers).
            review = await self._run_review(
                self.worktree, self.tool_spec, gate,
                prior_review=self.last_review, lead_rebuttal=lead_rebuttal, **self._dependency_kwargs(),
            )
        else:
            review = await self._run_review(self.worktree, self.tool_spec, gate, **self._dependency_kwargs())
        self._reviewed_manifest, self.reviewed_patch_id = binding.manifest, binding.patch_id
        self.reviewed_by = getattr(self._run_review, "reviewer", None)
        await _emit(
            self._monitor, "review.result", level=4,
            summary=f"co-lead {'approved' if review.approved else 'rejected'}",
            data={"approved": review.approved, "issues": list(review.issues),
                  "checks_adequate": review.checks_adequate, "rationale": review.rationale,
                  "patch_id": self.reviewed_patch_id, "member": self.reviewed_by},
        )
        self.last_review = review
        if self._base_ref is not None:
            _update_last_submission(
                getattr(self, "_link_dir", self._worktree_base), self.tool_spec.proposed_tool_name,
                review_approved=review.approved,
                review_issues=[_cap_text(i, 300) for i in review.issues],
            )
        return review

    async def commit(self, message: str) -> str:
        """Land one atomic commit (§9.9 ``approve_edit``) — the **only** place the runtime
        commits. Caller guarantees gate-pass ∧ review-pass. Records the commit on
        :attr:`last_commit_sha`, and **advances the per-attempt base ref**
        (in memory and on disk) to the commit it just landed, so nothing downstream mistakes an
        approved commit for a coder-slipped one.

        Advancing the base ref is also what makes the commit "banked" for
        :meth:`pending_changes`, and therefore what makes :meth:`aclose` reset only the work that
        came *after* this commit rather than skipping the reset entirely (F1).

        **Through the merge queue** (row K2) when the session lands on an authoring branch
        (``direct_branch``): :func:`merge_queue.land` commits on the session's own branch under the
        toolkit's lock, re-applying the change onto a moved base first, and fast-forwards the root
        checkout. A change the landing gives back (:class:`~auto_research.sandbox.merge_queue.LandingReturned`:
        a conflict, a failing CI pipeline or a changed patch the co-lead rejects at the new base)
        refunds this submission (not one its gate or review stage gave back spent, :meth:`_returned`)
        and hands the coder its next turn, then raises for the holder to read.
        A session built by hand on its own worktree commits on that worktree's branch alone."""
        manifest = self.last_gate.manifest if self.last_gate is not None else None
        if self._direct_branch is not None:
            from auto_research.sandbox.merge_queue import LandingReturned, land

            try:
                commit_sha = await land(self, message)
            except LandingReturned as exc:
                await self._returned(exc)
                raise
        else:
            commit_sha = await self.commit_on_branch(message)
        self.last_commit_sha = commit_sha
        if self.brief is not None:
            self.brief.lock("commit")  # the link's consumption milestone (C3)
        self.commits.append(commit_sha)
        # The base ref means "the commit this attempt's work sits on", so once approve_edit lands
        # one, that commit IS the base. Advancing it here corrects all three readers at once:
        # the §9.9 gate-entry backstop below (which reverts on a moved HEAD and cannot otherwise
        # tell this legitimate commit from a coder's illegitimate one — a later submit_for_review
        # reverted an approved commit, observed live), `aclose`'s failure reset (which would
        # otherwise reset *behind* a legitimate commit), and a resume's reopen of the link (row
        # K8), which opens its tree at the persisted value.
        self._base_ref = commit_sha
        self._persist_base_ref()
        # The committed work now lives in git; the snapshot record has nothing left to restore.
        discard_submission_snapshots(getattr(self, "_link_dir", self._worktree_base),
                                     self.tool_spec.proposed_tool_name)
        await _emit(
            self._monitor, "commit", level=3,
            summary=f"committed {self.tool_spec.proposed_tool_name} → {commit_sha[:10]}",
            data={"tool": self.tool_spec.proposed_tool_name, "commit_sha": commit_sha,
                  "branch": self.branch, "message": message},
        )
        self.env_note = await self._build_environments(manifest)
        return commit_sha

    async def commit_on_branch(self, message: str, *, trailers: Mapping[str, str] | None = None) -> str:
        """One commit of the judged changeset on the worktree's own branch (``approve_edit``), after
        the checks binding it to its verdict: the gate's manifest is the one the co-lead reviewed
        (or carried, :meth:`carry_review`) and the brief is the version it reviewed. Returns the SHA;
        the bookkeeping is :meth:`commit`'s."""
        manifest = self.last_gate.manifest if self.last_gate is not None else None
        # A real gate always records one (possibly empty); only an injected stub gate has none.
        if manifest is not None and self._reviewed_manifest is not None and manifest != self._reviewed_manifest:
            # commit ⇔ gate ∧ review over the SAME tree: a re-gate after a rebuttal may have judged
            # files the co-lead never saw (B3c-1 review 8).
            raise RuntimeError("the changeset changed after the co-lead reviewed it; submit again")
        if self.brief is not None and self.brief.sha256 != self.reviewed_spec_sha:
            # commit ⇔ review of the SAME brief (C3): the receipt names the version reviewed.
            raise RuntimeError("the brief changed after the co-lead reviewed it; submit again")
        try:
            # Before staging: a purge that cannot finish stops the commit, honestly.
            purge_bytecode(self.worktree)
        except OSError as exc:
            raise RuntimeError(f"stray bytecode in the toolkit could not be cleared: {exc}") from exc
        extra = {"trailers": trailers} if trailers else {}
        if manifest is not None:
            return self._approve_edit(self.worktree, message=message, manifest=manifest,
                                      base=self.last_gate.base, **extra)
        return self._approve_edit(self.worktree, message=message, **extra)

    def uncommit(self) -> None:
        """Undo a commit :meth:`commit_on_branch` made that did not land (the root checkout refused the
        fast-forward): the session branch back to its base, the work back in the tree."""
        _git_in(self.worktree, "reset", "-q", self._base_ref)

    def current_patch_id(self) -> str:
        """The patch id of the tree's change against its base now (``merge_queue.patch_id``)."""
        from auto_research.sandbox.merge_queue import change_patch, patch_id

        return patch_id(change_patch(self.worktree, self._base_ref))

    def moved_to(self, head: str) -> None:
        """The landing re-applied the change onto ``head``: it is the session's base from now on."""
        self._base_ref = head
        self._persist_base_ref()

    def carry_review(self, gate: GateReport) -> None:
        """The change re-applied onto a moved base has the patch id the co-lead approved: its verdict
        stands for the manifest the CI pipeline judged at the new base."""
        self._reviewed_manifest = gate.manifest

    async def adopt(self, sha: str) -> None:
        """A landing the run stopped in after its fast-forward (row K8: ``pipeline.land.intent``, and
        the authoring branch holds ``sha``): recorded as this session's commit, never landed again,
        with the commit tail a landing runs (the brief locked, the base advanced, the snapshots
        dropped, ``commit``, the environments the commit concerns built, read from the commit itself
        against its parent, ``merge_queue.commit_manifest``)."""
        from auto_research.sandbox.merge_queue import commit_manifest

        self.last_commit_sha = sha
        if self.brief is not None:
            self.reviewed_spec_sha = self.reviewed_spec_sha or self.brief.sha256
            self.brief.lock("commit")
        self.commits.append(sha)
        self._base_ref = sha
        self._persist_base_ref()
        discard_submission_snapshots(self._link_dir, self.tool_spec.proposed_tool_name)
        await _emit(
            self._monitor, "commit", level=3,
            summary=f"adopted {self.tool_spec.proposed_tool_name} → {sha[:10]} (landed before the run stopped)",
            data={"tool": self.tool_spec.proposed_tool_name, "commit_sha": sha, "branch": self.branch,
                  "adopted": True},
        )
        manifest = await asyncio.to_thread(commit_manifest, Path(self._toolkit_root), sha)
        self.env_note = await self._build_environments(manifest)

    def _persist_base_ref(self) -> None:
        """Record the session's base beside the ledger (its link's file), for a resume. Best-effort."""
        if self._direct_branch is None or self._base_ref is None:
            return
        try:
            _base_ref_path(self._worktree_base, self.target.name, self.link).write_text(
                self._base_ref, encoding="utf-8")
        except OSError:
            pass

    async def _returned(self, exc: Any) -> None:
        """A change the merge queue gave back (``merge_queue.LandingReturned``): the submission is
        refunded (a moved base is no fault of the coder's), except when the landing's gate or review
        stage gave it back with its retries spent or a failure likely to recur
        (``merge_queue.COUNTED_RETURNS``, main's ruling Q2); a verdict over the old tree no longer
        stands, and the coder, given ``exc.coder_text``, starts its next turn on the tree as the
        landing left it."""
        from auto_research.sandbox.merge_queue import COUNTED_RETURNS

        counted = exc.reason in COUNTED_RETURNS
        if not counted:
            self.submits_used = max(0, self.submits_used - 1)
        if exc.reason in ("conflict", "ci"):
            self.last_review = None
            self._reviewed_manifest = None
            self.reviewed_patch_id = None
        if exc.reason == "conflict":
            self.last_gate = None
        await _emit(
            self._monitor, "pipeline.land.returned", level=3,
            summary=f"{self.link}: landing gave the change back ({exc.reason}); the submission is "
                    + ("counted" if counted else "not counted"),
            data={"toolkit": self.target.name, "link": self.link, "reason": exc.reason, "counted": counted,
                  "files": list(exc.files), "base": self._base_ref, "submits_used": self.submits_used},
        )
        if exc.coder_text:
            try:
                await self.send(exc.coder_text)
            except Exception as error:  # noqa: BLE001 — the holder still reads the landing's answer
                await _emit(self._monitor, "pipeline.land.returned.error", level=3,
                            summary=f"the coder could not be handed its turn: {type(error).__name__}: {error}",
                            data={"error": repr(error)})

    async def _build_environments(self, manifest: dict[str, str] | None) -> str:
        """Build the environments a landed commit concerns (:func:`build_commit_environments`), from the root
        checkout it fast-forwarded; the note for the lead. Worktree mode (tests, benchmarks) commits to a
        branch nobody runs, and builds nothing."""
        if self._direct_branch is None:
            return ""
        return await build_commit_environments(self._toolkit_root, manifest, self.target, monitor=self._monitor,
                                               commit_sha=self.last_commit_sha)

    async def aclose(self) -> None:
        """Disconnect the coder; on a direct-branch attempt holding **unbanked** work, reset the
        tree to the per-attempt base ref (§9.9 failure counterpart to ``approve_edit`` — saves a
        patch artifact first, drops any coder-landed commit, leaves a clean tree at the right
        base).

        The guard is :meth:`pending_changes`, not :attr:`committed` (F1, 2026-09-09). The old
        guard asked *"did this session ever commit?"*, which is a latch that never clears, so a
        session that committed one tool and then kept working on a rejected second one exited
        **without** resetting. Its edits — ``lib/`` code, the ``skills/`` wrapper and a
        ``TOOL_MANIFEST`` entry — then stayed on disk, and because ``ToolkitRegistry.reload``
        discovers tools from the *tree* rather than from git, the rejected tool became callable
        and its figures reached an accepted report (slot 2, 2026-09-08; the same shape produced a
        scored quantity in slot 3). Asking the tree instead makes the reset fire on exactly the
        work that was never banked, whether or not a commit preceded it.

        A commit advances the base ref, so right after one ``pending_changes()`` is False and no
        reset happens; the empty-diff case also writes no patch artifact
        (``_save_diff_and_reset`` returns ``None``), so a clean close stays silent.

        Idempotent: a human interrupt closes the session from shielded cleanup (its normal
        ``finally`` is inside the cancelled scope), and the ``finally`` may still run afterwards —
        a second reset would discard a base ref's worth of nothing, but the disconnect and the
        patch artifact would be repeated for no reason. A close whose disconnect raised (C2b) has
        settled the tree; a later close (the run's teardown, C2c) retries the disconnect alone,
        because a reset to this session's base ref would roll the shared branch back past every
        commit a later link landed.
        """
        # Closed only once everything below finished (D8): a close cut short by a cancel — a
        # human /stop landing while the lead's own close disconnects the coder — leaves the
        # session open, so the stop's cleanup closes it again and the branch is still reset.
        # `_closing` keeps a second, concurrent call from running the same steps twice.
        if self._closed or getattr(self, "_closing", False):
            return
        self._closing = True
        try:
            # A halt's interrupt still under way ends before the program goes: the disconnect below
            # ends its turn anyway, so the close cancels it rather than wait on it.
            interrupting = getattr(self, "_interrupting", None)
            if interrupting is not None:
                interrupting.cancel()
                await asyncio.wait({interrupting})
            if getattr(self, "_disconnect_pending", False):
                await self._backend.stop()
                self._disconnect_pending = False
                self._closed = True
                return
            if self._env_tools is not None:
                self._env_tools.close()  # a tool still running writes nothing into the tree being reset
            await self._stop_ci()  # the coder's CI runs end before the tree is reset
            # B2: the background drive dies before the backend goes away and before the tree is
            # touched, so a coder cannot be writing into a worktree that is being reset under it.
            await self._cancel_drive()
            # A disconnect that raises is held until the tree is reset (C2b): raising at once left
            # the unbanked work in the tree the workers' registry reloads from.
            disconnect_error: Exception | None = None
            try:
                await self._backend.stop()
            except Exception as exc:  # noqa: BLE001 — raised below, once the tree is reset
                disconnect_error = exc
                await _emit(self._monitor, "coder.disconnect.error", level=3,
                            summary=f"coder disconnect failed: {type(exc).__name__}: {exc}",
                            data={"error": repr(exc)})
            if self._direct_branch is not None:
                # Git ignores bytecode and anything an untracked `.gitignore` hides, so `pending_changes`
                # alone would miss a planted `numpy.pyc` or a hidden `json/` package (B3c-1 reviews
                # 15-16): bytecode goes, and what was hidden becomes visible to the check and the reset.
                for step in (remove_untracked_ignores, purge_bytecode):  # each on its own
                    try:
                        await asyncio.to_thread(step, self.worktree)
                    except Exception as exc:  # noqa: BLE001 — reported like a failed reset, never raised
                        await _emit(self._monitor, "coder.tree_reset.error", level=3,
                                    summary=f"{step.__name__} failed: {type(exc).__name__}: {exc}",
                                    data={"error": repr(exc)})
            if self._direct_branch is not None and self.pending_changes():
                # The session's own tree (row K2): its uncommitted work saved as a patch in its link
                # folder, outside every tree, before the tree goes.
                reset = await _reset_direct_tree(
                    self.worktree, base_ref=self._base_ref, artifact_dir=self._link_dir,
                    monitor=self._monitor, tool_spec=self.tool_spec,
                )
                self.reset_patch, self.reset_failed = reset.patch, not reset.cleared
                self.reset_save_failed = reset.save_error is not None
            if self._direct_branch is not None and self.link_branch is not None:
                from auto_research.sandbox.merge_queue import remove_session_tree

                try:  # landed or not, the session's worktree and branch go with it
                    await asyncio.to_thread(remove_session_tree, self._toolkit_root, self.worktree,
                                            self.link_branch)
                    # No tree holds the work any more (the root checkout never did): a reset that
                    # failed before the removal leaves nothing behind, its patch the only copy.
                    self._tree_removed = True
                    self.reset_failed = False
                except Exception as exc:  # noqa: BLE001 — the launch prunes what is left; never raised
                    await _emit(self._monitor, "pipeline.session.remove_error", level=3,
                                summary=f"the session's worktree was not removed: {type(exc).__name__}: {exc}",
                                data={"error": repr(exc), "tree": str(self.worktree),
                                      "branch": self.link_branch})
            if self._env_tools is not None:
                # The candidate environments end with the attempt; a committed definition is built
                # again from the branch (B3c-4).
                try:
                    await asyncio.to_thread(self._env_tools.cleanup)
                except Exception as exc:  # noqa: BLE001 — reported, never raised from close
                    await _emit(self._monitor, "coder.env_cand.cleanup_error", level=3,
                                summary=f"candidate environments not removed: {type(exc).__name__}: {exc}",
                                data={"error": repr(exc)})
            # A failed disconnect leaves the session open (C2c): the run's teardown closes it
            # again, and that close retries the disconnect only (see the docstring).
            self._closed = disconnect_error is None
            if disconnect_error is not None:
                self._disconnect_pending = True
                raise disconnect_error
        finally:
            self._closing = False


def _build_backend(
    *,
    member: RoleModelConfig,
    worktree: Path,
    toolkit_root: Path,
    worktree_base: Path,
    system_prompt: str,
    ask_lead: Callable[..., Awaitable[str]],
    ask_human: Callable[..., Awaitable[str]],
    max_turns: int,
    monitor: Any | None,
    sdk_client_factory: Callable[[Any], Any],
    env_tools: Any | None = None,
    ci_run: Callable[[], Awaitable[str]] | None = None,
    target: ToolkitContract,
) -> CodingPipeline:
    """Build the coding pipeline ``member`` selects (its ``harness:``, ``coder.harness.PIPELINES``),
    through the contract (``coder.backend``): the host offers its services, the implementation gets
    the ones it declared, and an implementation that does not conform, or asks for a service the host
    does not offer, is refused (``ValueError``) before anything starts.

    Every implementation receives the same working tree, artifacts folder, role prompt, services and
    author environment (``_author_env``: the toolkit's default environment, read for the jail home
    the implementation names); how each hosts the services is its own business.

    ``member`` is passed in rather than read from config here so one caller can author with a
    member the config does not name, which is what lets a benchmark sweep the author across vendors
    while every other part of the flow stays byte-identical.

    ``env_tools`` (a :class:`~auto_research.sandbox.coder.env_tools.CandidateEnvs`) is the
    environment-tools service, its ``active/bin`` first on the author's ``PATH`` (env plan B3c-3);
    ``ci_run`` the ``run_ci`` service (:meth:`AuthoringSession.run_ci`); ``ask_lead`` and
    ``ask_human`` the ``message`` and ``ask_human`` services. ``sdk_client_factory`` is the program
    client seam (``PipelineLaunch.client_factory``).
    """
    from auto_research.sandbox.coder.backend import conformance_problems
    from auto_research.sandbox.coder.harness import pipeline_class

    try:
        implementation = pipeline_class(member.runtime)
    except ValueError as exc:
        raise ValueError(f"the author member {member.name!r} names the runtime {member.runtime!r}: "
                         f"{exc}") from exc
    problems = conformance_problems(implementation)
    if problems:
        raise ValueError(f"the coding pipeline {member.runtime!r} does not conform to the contract: "
                         + "; ".join(problems))
    services = PipelineServices(message=ask_lead, ask_human=ask_human, run_ci=ci_run,
                                env_tools=env_tools).granted(implementation.services)
    active_bin = services.env_tools.active_bin if services.env_tools is not None else None

    def author_env(*, home: Path, private_at: Path | None = None) -> dict[str, str] | None:
        return _author_env(toolkit_root, private_at, active_bin, home=home, target=target)

    launch = PipelineLaunch(
        member=member, tree=worktree, home=worktree_base, system_prompt=system_prompt,
        max_turns=max_turns, monitor=monitor, author_env=author_env,
        private_at=_author_private_at(worktree_base, toolkit_root), client_factory=sdk_client_factory,
    )
    return implementation.build(launch, services)


class Reopen(NamedTuple):
    """A coding link a resume reopens (row K8; ruling 7: from its last submission, no new credit):
    ``base_ref`` the base its tree sat on when the run stopped (persisted beside the ledger,
    :func:`_read_persisted_base_ref`), ``patch`` its last submission's snapshot (the ledger names
    which one; ``None``: none was taken), ``entry`` what the coder is told of that submission
    (:func:`_restored_note`; read off the ledger, never off the link folder's ``state.json``)."""

    base_ref: str
    patch: Path | None = None
    entry: dict | None = None


def build_authoring_session(
    tool_spec: ToolSpec,
    *,
    target: ToolkitContract | None = None,
    lead: Any,
    toolkit_root: Path,
    worktree_base: Path,
    colead: Any | None = None,
    human_handler: HumanHandler | None = None,
    coder: RoleModelConfig | None = None,
    allow_correlated_review: bool = False,
    run_gate: GateHook | None = None,
    run_review: ReviewHook | None = None,
    max_turns: int | None = None,
    submit_cap: int | None = None,
    debate_cap: int | None = None,
    direct_branch: str | None = None,
    worktree_factory: Callable[[Path, Path, str], Path] | None = None,
    sdk_client_factory: Callable[[Any], Any] | None = None,
    approve_edit: Callable[..., str] | None = None,
    monitor: Any | None = None,
    link: str | None = None,
    colead_member: str | None = None,
    reopen: Reopen | None = None,
) -> AuthoringSession:
    """Resolve config + hooks, make the session's worktree (§9.9, row K2), build the author harness
    (seeded via ``coder`` prompt + escalation tools), and return a **not yet connected**
    :class:`AuthoringSession`. Setup only — the git touches are the root checkout's clean-tree
    precondition, the session's worktree and branch, and the per-attempt base-ref record.
    ``await connect()`` on the returned session before driving it.

    ``direct_branch`` (the name kept for its callers): the authoring branch the session lands on
    through the merge queue. The coder works in ``<worktree_base>/<toolkit>/<link>/tree`` on branch
    ``ar/<run>/<link>`` off that branch's tip; ``link`` names the coding link (default the tool's
    name; a holder opening several links at once names each). ``None``: a session on a worktree
    ``worktree_factory`` makes, whose commit stays on its own branch (tests, benchmarks).

    ``coder`` is the author member; ``None`` means the one ``config/models.yaml`` names, which is
    every production caller. It carries **all three** author facts at once — the model id recorded
    and priced, the provider the review is routed away from, and the harness that spawns the author
    process — so they cannot be resolved separately and disagree. A benchmark passes a member
    directly to sweep the author across vendors with the rest of the flow byte-identical.

    ``allow_correlated_review`` is a **measurement** switch, off in production: it permits a co-lead
    sharing the author's provider, which the trust boundary otherwise refuses (§9.3). Set it only to
    measure what decorrelation is worth; the launch preflight still guards the configured roles.

    ``target`` is the toolkit the session authors into (kind B's target, the holder's grant
    ``grant.author_tools: [<toolkit>]``; a run passes it, ``agents.roles._ChainDriver``). The session
    carries it (:attr:`AuthoringSession.target`) and hands it to everything that judges the change:
    the default gate, the coder's CI runs, the default review's diff, the default commit and the
    structure context and author environment built here. ``None`` only for a session built by hand
    (a test, a benchmark): the unbound default, ``toolkit_contract.pipeline_toolkit``. ``toolkit_root``
    is the checkout the coder edits (``target.root`` in a run; a clone in a test).

    ``colead_member`` names the ``analyst_colead`` member the default review routes to (a holder's
    chosen layout, row K6: ``review.select_pipeline_pair``); ``None``: the first decorrelated one.

    ``reopen`` (row K8, with ``direct_branch``): the link a resume reopens. Its tree opens at the
    recorded base (which the authoring branch must hold) rather than the tip, and its last
    submission's patch is applied there, so the coder goes on from that tree (``reopen`` on the
    contract, with the restored note); a landing onto the moved tip re-applies it as any landing
    does. A patch that no longer applies leaves the tree at its base, its note naming the patch.
    """
    from auto_research.toolkit_contract import pipeline_toolkit

    target = target if target is not None else pipeline_toolkit()
    toolkit_root = Path(toolkit_root)
    worktree_base = Path(worktree_base)
    # Every row this session records — the coder's, the CI pipeline's, the co-lead's — carries the
    # coding link's number and brief id once the lead's chain names them (B5c): the session's
    # `link_tags`, filled when the link opens.
    link_tags: dict[str, Any] = {}
    if monitor is not None:
        monitor = LinkTagged(monitor, link_tags)
    if coder is None:
        from auto_research.sandbox.coder.harness import coder_member

        coder = coder_member()
    coder_model = coder.model
    if run_gate is None:
        from auto_research.sandbox.gate import run_gate as _real_gate

        async def run_gate(worktree: Path, spec: ToolSpec) -> GateReport:
            # The default gate stops with its session's halt: its test runs go through a runner the
            # session holds (``AuthoringSession._runner``); an injected gate keeps its two arguments.
            with session_slot[0]._runner() as runner:
                return await _real_gate(worktree, spec, target=target, runner=runner)
    if run_review is None:
        from auto_research.sandbox.review import make_review_hook

        # Forward the monitor: without it the co-lead built from config gets `monitor=None`,
        # so its ReAct actions (tool calls, web searches, its reasoning steps) never reach the
        # run record — only the AuthoringSession's own `review.result` verdict does. That made
        # the one provider-decorrelated check in `commit ⇔ gate ∧ review` the only actor whose
        # work was invisible.
        run_review = make_review_hook(
            colead=colead, author_provider=coder.provider, monitor=monitor,
            allow_correlated=allow_correlated_review, target=target, colead_member=colead_member,
        )
    max_turns = max_turns if max_turns is not None else _cap("tool_author_max_turns", 50)
    submit_cap = submit_cap if submit_cap is not None else _cap("tool_author_submit_cap", 5)
    debate_cap = debate_cap if debate_cap is not None else _cap("tool_author_debate_cap", 3)
    worktree_factory = worktree_factory or _create_worktree
    sdk_client_factory = sdk_client_factory or _default_sdk_client_factory
    approve_edit = approve_edit or partial(_DEFAULT_APPROVE_EDIT, target=target)

    # A worktree per link (row K2, P2 §9.9's runtime git): with ``direct_branch`` (a run's authoring
    # branch) the coder works in ``authoring/<toolkit>/<link>/tree`` on its own branch
    # ``ar/<run>/<link>``, taken off the authoring branch's tip, and the change lands through the
    # merge queue (``merge_queue.land``); no coder edits the root checkout, which only fast-forwards.
    # The root's precondition (on the authoring branch, clean) is asserted here as at launch. Without
    # it (a test, a benchmark) the caller's ``worktree_factory`` makes the worktree and a commit stays
    # on its branch.
    from auto_research.sandbox import merge_queue

    base_ref: str | None = None
    link = link or tool_spec.proposed_tool_name
    link_dir: Path = worktree_base
    link_branch: str | None = None
    restored_submission = None
    if direct_branch is not None:
        check_toolkit_branch_clean(toolkit_root, direct_branch)
        branch = direct_branch
        link_dir = merge_queue.link_folder(worktree_base, target.name, link)
        link_branch = merge_queue.session_branch(merge_queue.run_of(worktree_base), link)
        worktree = link_dir / "tree"
        # The session's base B0, per attempt: the authoring branch's tip now. A failed attempt's tree
        # is reset to it (its patch saved first); a landing compares the tip it finds with it.
        base_ref = merge_queue.branch_tip(toolkit_root, direct_branch)
        if reopen is not None:
            if not _is_ancestor(toolkit_root, reopen.base_ref, base_ref):
                raise RuntimeError(f"the recorded base {reopen.base_ref[:12]} of link {link} is not on "
                                   f"{direct_branch}; the link cannot reopen on it")
            base_ref = reopen.base_ref
        merge_queue.open_session_tree(toolkit_root, worktree, link_branch, base_ref)
        # Persisted beside the ledger (the link folder is the coder's to write), for a resume.
        try:
            _base_ref_path(worktree_base, target.name, link).write_text(base_ref, encoding="utf-8")
        except OSError:
            pass  # best-effort, as every record of it
        # Restore an interrupted attempt's latest submission of this link (the pre-gate checkpoint):
        # only onto the exact base ref it was taken from. A restore failure discards the record and
        # starts clean — the snapshot is an economy, never a dependency.
        found = None if reopen is not None else find_submission_snapshot(
            link_dir, tool_spec.proposed_tool_name, base_ref=base_ref)
        if reopen is not None and reopen.patch is not None:
            try:
                restore_submission_snapshot(worktree, reopen.patch)
                restored_submission = dict(reopen.entry or {})
            except Exception:  # noqa: BLE001 — the tree stays at its base; the note says where the work is
                restored_submission = {**(reopen.entry or {}), "unapplied": str(reopen.patch)}
        if found is not None:
            patch, state = found
            try:
                restore_submission_snapshot(worktree, patch)
                restored_submission = state["submits"][-1]
            except Exception:  # noqa: BLE001 — an unappliable snapshot must not block authoring
                discard_submission_snapshots(link_dir, tool_spec.proposed_tool_name)
    else:
        branch = f"tool/{tool_spec.proposed_tool_name}-{uuid.uuid4().hex[:8]}"
        worktree = worktree_factory(toolkit_root, worktree_base, branch)

    structure_context = _build_structure_context(worktree, target)
    system_prompt = load_prompt("coder")
    # The handler is built before the session it parks questions on, so it reaches it late. A
    # one-slot holder rather than a forward reference: the backend captures the handler at
    # construction and must not capture a session that does not exist yet.
    session_slot: list[Any] = [None]
    ask_lead = _make_ask_lead_handler(lambda: session_slot[0], lead=lead, monitor=monitor)
    ask_human = _make_ask_human_handler(
        human_handler, session_ref=lambda: session_slot[0], lead=lead, model=coder_model,
        monitor=monitor,
    )
    # The attempt's candidate environments (B3c-3): in the artifacts dir, never in the tree the gate
    # scans, removed when the session closes.
    from auto_research.sandbox.coder.env_tools import CandidateEnvs

    # A caller with no artifacts dir passes the toolkit as `worktree_base`; candidates there would
    # dirty the tree the gate scans, so that session has no environment tools (as `_author_private_at`).
    cand_root = link_dir / "envs_cand"
    inside = [root.resolve() for root in (toolkit_root, worktree)]
    # Handed to the backend and kept by the session as one object: its tools answer "not run" once the
    # session halted (`_SessionEnvTools`).
    env_tools = None if any(cand_root.resolve().is_relative_to(root) for root in inside) else _SessionEnvTools(
        CandidateEnvs(worktree, CandidateEnvs.attempt_dir(cand_root, tool_spec.proposed_tool_name)),
        lambda: session_slot[0])

    async def ci_run() -> str:  # the coder's `run_ci`, on the session built below
        return await session_slot[0].run_ci()

    try:
        backend = _build_backend(
            member=coder,
            env_tools=env_tools,
            ci_run=ci_run,
            worktree=worktree,
            # The author's shell imports the tree it edits (first on its PYTHONPATH), never the root.
            toolkit_root=worktree,
            # Its artifacts dir, jail label and launcher: the link's own folder, so parallel sessions
            # share no settings home and write nothing of one another's.
            worktree_base=link_dir,
            system_prompt=system_prompt,
            ask_lead=ask_lead,
            ask_human=ask_human,
            max_turns=max_turns,
            monitor=monitor,
            sdk_client_factory=sdk_client_factory,
            target=target,
        )
    except BaseException:
        if link_branch is not None:
            merge_queue.remove_session_tree(toolkit_root, worktree, link_branch)
        raise
    session = AuthoringSession(
        tool_spec=tool_spec, backend=backend, worktree=worktree, branch=branch, base_ref=base_ref,
        structure_context=structure_context, run_gate=run_gate, run_review=run_review,
        approve_edit=approve_edit, direct_branch=direct_branch, toolkit_root=toolkit_root,
        worktree_base=worktree_base, submit_cap=submit_cap, debate_cap=debate_cap, monitor=monitor,
        coder_model=coder_model, coder_runtime=coder.runtime, restored_submission=restored_submission,
        env_tools=env_tools, target=target, link=link, link_dir=link_dir, link_branch=link_branch,
    )
    session_slot[0] = session
    session.link_tags = link_tags
    return session


class LinkTagged:
    """A run monitor whose every row carries one coding link's tags (B5c): ``tags`` (``link``, the
    link's number in its lead turn; ``brief_id``) join each row's data, read when the row is
    written, so a link numbered after the session was built is still named. Everything else is
    the wrapped monitor's."""

    def __init__(self, monitor: Any, tags: dict[str, Any]) -> None:
        self._monitor = monitor
        self.tags = tags

    async def record(self, *args: Any, data: Mapping[str, Any] | None = None, **kwargs: Any) -> Any:
        return await self._monitor.record(*args, data={**dict(data or {}), **self.tags}, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._monitor, name)


async def propose_and_pr(
    tool_spec: ToolSpec,
    *,
    target: ToolkitContract | None = None,
    lead: Any,
    toolkit_root: Path,
    worktree_base: Path,
    colead: Any | None = None,
    human_handler: HumanHandler | None = None,
    coder: RoleModelConfig | None = None,
    allow_correlated_review: bool = False,
    run_gate: GateHook | None = None,
    run_review: ReviewHook | None = None,
    gate_rework_cap: int | None = None,
    review_rework_cap: int | None = None,
    max_turns: int | None = None,
    direct_branch: str | None = None,
    worktree_factory: Callable[[Path, Path, str], Path] | None = None,
    sdk_client_factory: Callable[[Any], Any] | None = None,
    approve_edit: Callable[..., str] | None = None,
    monitor: Any | None = None,
) -> MergeFlowResult:
    """Author a tool from a ``ToolSpec`` and drive the bounded rework loop (§9.3).

    Returns a :class:`MergeFlowResult`. ``committed`` ⇔ gate-pass ∧ co-lead review-pass — one
    atomic commit landed on ``branch`` via ``approve_edit`` (step 6), and ``commit_sha`` is
    its real sha. ``failed`` / ``needs_human`` ⇒ no commit and the lead raises to the human
    (§9.7). Raises :class:`HumanInputRequired` if the author needs a human and none is wired
    (headless fail-safe).

    ``direct_branch`` names the authoring branch the change lands on through the merge queue (row
    K2): the author works in the link's own worktree off that branch's tip, and a **non-committed**
    attempt has its work saved as a patch in the link's folder before the worktree is removed.
    ``None`` keeps a worktree ``worktree_factory`` makes, landing nowhere (tests/benchmarks).

    ``coder`` is the author member (``None`` = the configured one, every production caller) and
    ``allow_correlated_review`` is the measurement-only switch that permits a same-provider
    co-lead; both are documented on :func:`build_authoring_session`, as is ``target`` (the toolkit
    authored into).

    ``colead`` is the GPT co-lead reviewer (an ``AnalystColeadAgent``); when ``None`` the
    default ``run_review`` builds one from config, routed to a member whose provider differs
    from the author's (``review.make_review_hook``). Injectable seams
    (``run_gate``/``run_review``/``worktree_factory``/``sdk_client_factory``/``approve_edit``)
    let the loop and the commit be exercised deterministically without a live LLM or git.
    """
    gate_rework_cap = gate_rework_cap if gate_rework_cap is not None else _cap("tool_author_gate_rework_cap", 3)
    review_rework_cap = review_rework_cap if review_rework_cap is not None else _cap("tool_author_review_rework_cap", 2)
    session = build_authoring_session(
        tool_spec, target=target, lead=lead, toolkit_root=toolkit_root, worktree_base=worktree_base,
        colead=colead, human_handler=human_handler, coder=coder,
        allow_correlated_review=allow_correlated_review, run_gate=run_gate,
        run_review=run_review, max_turns=max_turns, direct_branch=direct_branch,
        worktree_factory=worktree_factory, sdk_client_factory=sdk_client_factory,
        approve_edit=approve_edit, monitor=monitor,
    )

    await session.connect()
    try:
        await session.drive(session.initial_message)
        gate_attempts = 0
        review_attempts = 0
        gate = await session.run_gate_step()
        while True:
            if not gate.passed:
                if gate_attempts >= gate_rework_cap:
                    return MergeFlowResult(
                        tool_spec_id=tool_spec.id, status="failed", branch=session.branch,
                        gate_report=gate, reason=f"gate rework cap exhausted: {gate.reason}",
                    )
                gate_attempts += 1
                await session.drive(_gate_feedback_message(gate))
                gate = await session.run_gate_step()
                continue

            review = await session.run_review_step(gate)
            if not review.approved:
                if review_attempts >= review_rework_cap:
                    return MergeFlowResult(
                        tool_spec_id=tool_spec.id, status="failed", branch=session.branch,
                        gate_report=gate, review=review,
                        reason=f"review rework cap exhausted: {review.rationale}",
                    )
                review_attempts += 1
                await session.drive(_review_feedback_message(review))
                # A code change can break the gate — re-run it before re-review.
                gate = await session.run_gate_step()
                continue

            # Commit ⇔ gate-pass ∧ co-lead review-pass (§9.9). The co-lead drafts the commit
            # subject; fall back to the tool name if it left it empty.
            message = review.commit_summary.strip() or tool_spec.proposed_tool_name
            from auto_research.sandbox.merge_queue import LandingReturned

            try:
                commit_sha = await session.commit(message)
            except LandingReturned as returned:
                # The landing gave the change back (a moved base): the coder's turn it started is
                # waited for, then the tree is judged again, counted as a gate rework.
                if gate_attempts >= gate_rework_cap:
                    return MergeFlowResult(
                        tool_spec_id=tool_spec.id, status="failed", branch=session.branch,
                        gate_report=gate, review=review, reason=f"landing returned the change: {returned}",
                    )
                gate_attempts += 1
                while session.drive_status == "working":
                    await session.wait_for_event(3600.0)
                session.take_drive_result()
                gate = await session.run_gate_step()
                continue
            return MergeFlowResult(
                tool_spec_id=tool_spec.id, status="committed", branch=session.branch,
                commit_sha=commit_sha, gate_report=gate, review=review,
                reason="gate-pass and co-lead review-pass",
            )
    except HumanInputRequired:
        raise  # §9.8 fail-safe must reach the caller — never silently become a "failed".
    except PipelineStartFailed as exc:
        # The coding program never came up: an infrastructure fault, its own recorded cause.
        return MergeFlowResult(
            tool_spec_id=tool_spec.id, status="failed", branch=session.branch, cause="start_failed",
            reason=f"the coding program did not start (an infrastructure fault): {exc}",
        )
    except Exception as exc:  # noqa: BLE001
        # A gate/author/review error (e.g. a git hiccup, a decode error) is an honest failure,
        # not a reason to crash the whole research run. The lead surfaces it per §9.6/§9.7.
        return MergeFlowResult(
            tool_spec_id=tool_spec.id, status="failed", branch=session.branch,
            reason=f"authoring aborted by unexpected error: {type(exc).__name__}: {exc}",
        )
    finally:
        # §9.9 failure counterpart to approve_edit: disconnect the coder and, on a non-committed
        # direct-branch attempt, reset the tree to the per-attempt base ref (a phantom tool never
        # surfaces to re-running workers; any coder-landed commit is dropped). See AuthoringSession.aclose.
        await session.aclose()

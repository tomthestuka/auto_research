"""The deterministic mergeability gate — Phase 2 step 3 (CLAUDE.md §9.4/§9.5).

``run_gate`` is the real ``GateHook`` that ``merge_flow.propose_and_pr`` drives the
rework loop against. It is the **trust boundary** and it is *code, not an LLM opinion*:
it verifies an authored tool against properties that must hold and returns a machine-
readable :class:`~auto_research.schemas.merge.GateReport` fed back to the author on
rejection (L2).

It is the toolkit's CI pipeline (D18): named jobs (:data:`JOBS`), each ``pass | fail |
skip(reason)`` on the report in order, every one required — the orchestration holds the list
and each job's checks, and nothing a toolkit declares removes one. ``passed`` comes from the
jobs alone (:func:`_passed`). The jobs, by the checks each runs:
  change_scope    structural.changes_allowed, structural.tests_left_tree_unchanged
  environments    structural.env_resolves, structural.env_definition.<name>, layer_b.env.<name>
  no_fabrication  no_fabrication.*
  structural      structural.test_present, .tool_manifest_entry, .manifest_keys, .manifest_literal
  minting         structural.argument_kinds, structural.return_roles, provenance.figure_shape,
                  layer_b.returns.* (G15; .roles: what each tool returns against its declared roles)
  tests           layer_b.pytest, determinism, layer_b.data, layer_b.export
  regression      layer_b.regression (each package's earlier fast tests)
then each job the toolkit declares in its ``ci.yaml`` (bound at the launch, ``toolkit_contract.declared_ci``;
step 6 K3) as ``toolkit.<name>``, its one check of that name: pytest over the job's test paths, outside
every package and ``envs/``, in its environment, with its marks; every one required.
The test jobs run the toolkit's test classes (the contract's ``test_classes``): a change's own
tests of every class but ``live`` (no network here), twice; the earlier ``fast`` ones once; each
``data("<name>")`` test on the data set it names: a product of the run's store the toolkit's ``ci.yaml``
declares and the launch pinned (``toolkit_contract.declared_data_sets``), seeded on the test's request
into the run's throwaway store — a data test skipped here fails the change. Hermetic: a run whose
packages declare a store tool or name a data set gets a throwaway store of its own (``store.ci``),
never the real one; ``layer_b.returns.store`` judges what each new tool wrote there.

The checks keep their two historical layers on the report (``layer_a``/``layer_b``):
  Layer A (generic, domain-blind)  — the no-fabrication scan, structural checks,
                                     determinism (same per-test outcomes across two
                                     runs), provenance.
  Layer B (the tool's own tests)   — run pytest in the worktree; then the toolkit's
                                     earlier fast tests once (``layer_b.regression``).

The no-fabrication scan is split into precision tiers so it stays high-precision on
real toolkit code (which is full of legitimate hardcoded numeric arrays — XSPEC
parameter vectors, energy bins):
  Tier 1 HARD-FAIL  — banned vocabulary (comments/docstrings/strings), any RNG (seeded
                      or not), placeholder function bodies.
  Tier 3 FINDING    — incompleteness-marker vocabulary (e.g. a test "stub", "not
                      implemented"), a banned word inside an explicit negation (prose stating
                      the discipline rather than breaking it), and numeric-literal arrays
                      returned/plotted/framed: recorded on the report but NOT a failure; the
                      step-4 co-lead judges intent.

All scan lists live in ``config/code_gate.yaml`` (tunable without a code edit).

The scanners are pure functions over file *contents* so they unit-test without a real
worktree; the worktree-level orchestration (git enumeration, pytest) is injectable via
the ``test_runner`` seam, mirroring ``merge_flow``'s deterministic-test design.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, NamedTuple

import yaml

from auto_research.config_paths import code_gate_yaml, load_yaml, orchestration_yaml
from auto_research.sandbox import returns
from auto_research.sandbox.registry import manifest_literal, manifest_rebinding
from auto_research.schemas import GATE_JOBS, CheckResult, GateJob, GateReport, ToolSpec
from auto_research.schemas.merge import jobs_pass, required_jobs
from auto_research.toolkit_contract import (
    CI_FILE,
    CI_JOB_PREFIX,
    CiJob,
    ToolkitContract,
    declared_ci,
    pipeline_toolkit,
    shared_folders,
    toolkits,
)


# ----------------------------------------------------------------------------
# Config (config/code_gate.yaml) — the single place a human tunes the scan
# ----------------------------------------------------------------------------


@lru_cache(maxsize=4)
def _load_yaml(path: Path) -> dict:
    """Read one config file, cached on its path (best-effort: absent reads as empty)."""
    try:
        with path.open("r", encoding="utf-8") as f:
            return load_yaml(f) or {}
    except OSError:
        return {}


def _code_gate_config() -> dict:
    """The scan lists this process is configured with."""
    return _load_yaml(code_gate_yaml())


# ----------------------------------------------------------------------------
# Target enumeration — which .py files (and which added lines) the scan covers
# ----------------------------------------------------------------------------

def _target(target: ToolkitContract | None) -> ToolkitContract:
    """The toolkit a CI function judges: ``target``, the session's (``AuthoringSession.target``,
    handed to every function here by the session and by :func:`run_gate`); ``None`` only for a
    function run by hand, which takes the unbound default (``toolkit_contract.pipeline_toolkit``)."""
    return target if target is not None else pipeline_toolkit()


def _in_package(rel: str, target: ToolkitContract) -> bool:
    """Whether a toolkit-relative path is a top-level package of ``target`` (its contract's
    ``package_glob``) or inside one. Top-level only: `tools/evil_utils/` lies inside `tools/`, which
    is no package."""
    return target.is_package(rel.split("/", 1)[0])


#: A software-environment definition file (env plan B3c): ``envs/<name>/<one of its files>``.
_ENV_DEF_RE = re.compile(
    r"^envs/([a-z0-9][a-z0-9_-]{0,47})/(?:env\.yaml|env\.lock|env\.pip|activate\.sh|boot\.py)$"
)
#: Pinned lists, checked line by line by the environment validator rather than scanned as prose.
_ENV_PINNED_RE = re.compile(r"^envs/[^/]+/env\.(?:lock|pip)$")


def _gated(rel: str, target: ToolkitContract) -> bool:
    """Whether a changed path is the coder's to change: a ``*_utils`` package file or an
    environment definition file, named without glob characters (git reads ``*?[`` in a pathspec
    as a pattern; a name is only ever a name here)."""
    # `.gitattributes`/`.gitmodules`/`.gitignore` change what git does to, or shows of, every other
    # file (filters, encodings, submodules, hiding): never the coder's.
    try:
        rel.encode("utf-8")  # a name that is not UTF-8 (surrogate-escaped) is never a judged name
    except UnicodeEncodeError:
        return False
    return bool((_in_package(rel, target) or _ENV_DEF_RE.match(rel)) and not re.search(r"[*?\[\\]", rel)
                and Path(rel).name not in (".gitattributes", ".gitmodules", ".gitignore"))


def _clear_index_lock(root: Path) -> None:
    """Remove the ``index.lock`` a git call the runtime timed out (and killed) left behind; only the
    runtime runs git in the toolkit (the coder's ``.git`` is read-only), so nothing else holds it.
    The git dir is ``.git`` itself or, in a linked worktree, the folder its ``.git`` file names."""
    dot_git = Path(root) / ".git"
    git_dir = dot_git
    if dot_git.is_file() and not dot_git.is_symlink():
        text = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        if text.startswith("gitdir:"):
            git_dir = (Path(root) / text.split(":", 1)[1].strip()).resolve()
    lock = git_dir / "index.lock"
    if lock.is_file() and not lock.is_symlink():
        lock.unlink(missing_ok=True)


def _git(worktree: Path, *args: str) -> str:
    # surrogateescape: a latin-1 byte in a diff or a file name is carried, never a crash (a byte
    # that is not UTF-8 killed the authoring flow, B3c-1 review 10); the file-level check then
    # reports an undecodable file.
    try:
        out = subprocess.run(
            ["git", "-c", "core.quotePath=false", *args], cwd=str(worktree), capture_output=True,
            check=True, timeout=300,  # a hang is an error
        )
    except subprocess.TimeoutExpired:
        _clear_index_lock(Path(worktree))
        raise
    # Bytes decoded by hand: text mode would turn a lone CR into a line break, shifting git's lines.
    return out.stdout.decode("utf-8", "surrogateescape")


def _head_file(worktree: Path, rel: str) -> str:
    """``rel`` as committed at HEAD, or ``""`` when HEAD has no such file."""
    proc = subprocess.run(["git", "-C", str(worktree), "show", f"HEAD:{rel}"],
                          capture_output=True, text=True, errors="surrogateescape", timeout=300)
    return proc.stdout if proc.returncode == 0 else ""


def _status(worktree: Path) -> list[tuple[str, str]]:
    """``(XY code, path)`` per changed path, from ``git status --porcelain -z -uall``: NUL-separated,
    so a name with spaces or non-ASCII characters is the name itself, never git's quoted form; a
    rename yields its new path (the old one is consumed)."""
    raw = _git(worktree, "status", "--porcelain", "-z", "-uall").split("\0")
    out, i = [], 0
    while i < len(raw):
        entry = raw[i]
        i += 1
        if len(entry) < 4:
            continue
        code, rel = entry[:2], entry[3:]
        if "R" in code or "C" in code:
            i += 1  # the original path of a rename or copy follows (index or work-tree side)
        out.append((code, rel))
    return out


def collect_all_changes(worktree: Path) -> list[str]:
    """Every changed path in ``worktree``, **unfiltered** — the wide enumeration (F2).

    :func:`collect_targets` answers *"which files does this tool consist of"* and so drops
    everything outside a ``*_utils`` package. That filter was then reused to answer *"did the
    author touch anything it should not"*, over a list from which it had already removed every
    violation — a check that could not fail for any input. Measured live 2026-09-08 (slot 4): 193
    changed lines in the toolkit's hand-built trusted catalog writer (a package outside the glob) were
    never scanned, never tested, never shown to the reviewer, reported as "only allowed paths
    touched", and unstageable — yielding a commit whose staged code imports a symbol defined only
    in an unstaged file, so it does not run on a clean checkout.

    This is the separate query that question needs. Ignored files never appear (``git status``
    omits them), so ``__pycache__`` and ``.pytest_cache`` do not show up here.
    """
    return sorted({rel for _code, rel in _status(worktree) if rel})


def collect_targets(worktree: Path, target: ToolkitContract | None = None) -> dict[Path, set[int] | None]:
    """Map each changed/new ``*_utils`` ``.py`` file → its added line numbers.

    A value of ``None`` means "scan the whole file" (a new, untracked file). For a
    modified tracked file, the value is the set of added line numbers parsed from the
    unified diff, so AST hits on pre-existing template lines are never reported. ``target``: the
    toolkit whose packages count (:func:`_target`).
    """
    target = _target(target)
    targets: dict[Path, set[int] | None] = {}
    # -uall lists each file inside a new untracked directory (not just the dir).
    for code, rel in _status(worktree):
        # Track every changed/new file under a ``*_utils`` package — not only ``.py``.
        # Shell reduction scripts and other text artifacts are part of the tool and must
        # be gated and staged too (§9.2). The package filter keeps scratch outside a
        # ``*_utils`` package invisible, so explicit-path staging never leaks it (§9.9).
        if not _gated(rel, target):
            continue
        path = worktree / rel
        if not path.is_file():
            continue
        if "?" in code or code.strip() == "A":
            targets[path] = None  # untracked / newly added → whole file
        else:
            targets[path] = _added_lines(worktree, rel)
    return targets


def collect_deleted(worktree: Path, target: ToolkitContract | None = None) -> list[str]:
    """Gated paths (:func:`_gated`) the changeset deletes. :func:`collect_targets` lists files that
    exist; a deletion must be staged and shown too, or the commit holds a tree the gate never saw
    (B3c-1 review: a deleted ``env.lock`` turned a validated definition into an invalid one)."""
    target = _target(target)
    return sorted({rel for code, rel in _status(worktree)
                   if "D" in code and _gated(rel, target)
                   and (not os.path.lexists(worktree / rel) or (worktree / rel).is_dir())})


def _touched_packages(worktree: Path, targets: dict[Path, set[int] | None],
                      target: ToolkitContract) -> dict[str, Path]:
    """Map each touched ``*_utils`` package name → its package root under the worktree.

    Derived from the gate's own enumerated changeset (:func:`collect_targets`), so the
    gate verifies **where the tool actually landed** rather than trusting the brief's
    advisory ``target_domain`` — which the lead free-fills, cannot correct in-run, and
    doomed run #12's chain when it wrote a descriptive label instead of the bare dir name
    ([A12]). The package is the first ``*_utils`` segment of each relative path (toolkits
    are top-level packages under the toolkit root); insertion order is preserved.
    """
    pkgs: dict[str, Path] = {}
    for path in targets:
        for part in path.relative_to(worktree).parts:
            if target.is_package(part):
                pkgs.setdefault(part, worktree / part)
                break
    return pkgs


def _added_lines(worktree: Path, rel: str) -> set[int]:
    """Added line numbers (new-file side) from ``git diff`` of one modified file."""
    # --text: a file over core.bigFileThreshold would show as "Binary files differ" and yield no
    # added lines, leaving all of it unscanned.
    diff = _git(worktree, "diff", "--text", "--unified=0", "--", rel)
    added: set[int] = set()
    new_lineno, in_hunk = 0, False
    for line in diff.split("\n"):
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            new_lineno, in_hunk = (int(m.group(1)), True) if m else (new_lineno, in_hunk)
            continue
        if not in_hunk or line.startswith("\\"):
            continue  # file headers; "\ No newline at end of file" names no line
        if line.startswith("+"):  # every `+` inside a hunk, `+++` included, is an added line
            added.add(new_lineno)
            new_lineno += 1
        elif not line.startswith("-"):
            new_lineno += 1
    return added


# ----------------------------------------------------------------------------
# Layer A.1 — the no-fabrication scan (pure; the unit-testable core)
# ----------------------------------------------------------------------------


def _in_scope(lineno: int, added: set[int] | None) -> bool:
    return added is None or lineno in added


def _match_vocabulary(text_low: str, vocab: list[str]) -> list[str]:
    """Banned phrases present in ``text_low`` (already lowercased), whole-word matched."""
    return [
        phrase
        for phrase in vocab
        if re.search(r"(?<![A-Za-z0-9])" + re.escape(phrase) + r"(?![A-Za-z0-9])", text_low)
    ]


# Clause boundaries: a comma, semicolon, colon, or a dash used as punctuation. A negation
# governing one clause says nothing about the next, which is exactly what separates prose
# stating the discipline from prose deferring the work.
_CLAUSE_BOUNDARY = re.compile(r"[,;:]|\s--?\s|\s[—–]\s|—")
_NEGATION_WORDS = frozenset({"no", "not", "never", "cannot", "nor", "neither", "without"})
_NEGATION_PHRASES = ("rather than", "instead of")


def _negated(text_low: str, phrase: str) -> bool:
    """Whether ``phrase`` sits inside an explicit negation, in the same clause.

    A banned word appearing in a negated construction is the §9.5 discipline being *stated*,
    not violated — "the tool can never fabricate a benchmark", "without any fabricated
    fixture", "on real data rather than a fabricated CSV". Hard-failing those rejects a tool
    for documenting the very rule the scan enforces, which cost a real submission live
    (2026-09-02). Such a match is demoted to the co-lead-judged finding tier, the same
    treatment already given to bare descriptors and to RNG patterns.

    **Scope is the clause, not a token window.** A window is wrong in the direction that
    matters: ``# where the reduction has not run yet, emit fake data for now`` negates
    *running the reduction* and then positively instructs the fabrication, and a proximity
    rule reads that as exculpatory. Requiring the cue in the same comma/semicolon-delimited
    clause, before the phrase, keeps that a hard fail while demoting the honest disclosures.
    A missed negation degrades to today's hard fail; a spurious one degrades to a finding the
    co-lead reads — both directions stay safe.
    """
    index = text_low.find(phrase)
    if index < 0:
        return False
    clause = _CLAUSE_BOUNDARY.split(text_low[:index])[-1]
    if any(p in clause for p in _NEGATION_PHRASES):
        return True
    return bool(_NEGATION_WORDS & set(re.findall(r"[a-z']+", clause)))


def _dotted_name(node: ast.AST) -> str:
    """Reconstruct a dotted attribute/name chain (``np.random.default_rng``)."""
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


# The built-in AST detectors `finding_code_patterns` can switch on by name; every
# other entry in that list is a dotted code pattern (matched by _matches_code_pattern).
_FINDING_DETECTORS = frozenset(
    {"literal_array_return", "literal_array_plot", "literal_array_dataframe"}
)


def _matches_code_pattern(dotted: str, pattern: str) -> bool:
    if not dotted:
        return False
    if pattern.startswith("."):
        return dotted.endswith(pattern)
    padded = "." + dotted + "."
    return (
        dotted == pattern
        or dotted.startswith(pattern + ".")
        or dotted.endswith("." + pattern)
        or ("." + pattern + ".") in padded
    )


def _is_numeric_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return _is_numeric_literal(node.operand)
    return False


def _is_numeric_literal_seq(node: ast.AST) -> bool:
    return (
        isinstance(node, (ast.List, ast.Tuple))
        and len(node.elts) > 0
        and all(_is_numeric_literal(e) for e in node.elts)
    )


def _body_without_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return body[1:]
    return body


def _is_placeholder_body(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    # Skip abstract methods — an empty body is their contract, not a placeholder.
    for dec in node.decorator_list:
        if _dotted_name(dec).endswith("abstractmethod"):
            return False
    body = _body_without_docstring(node.body)
    if len(body) != 1:
        return False
    stmt = body[0]
    if isinstance(stmt, ast.Pass):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
        return True
    if isinstance(stmt, ast.Raise):
        exc = stmt.exc
        name = ""
        if isinstance(exc, ast.Call):
            name = _dotted_name(exc.func)
        elif isinstance(exc, ast.Name):
            name = exc.id
        if name.endswith("NotImplementedError"):
            return True
    return False


def scan_python_source(
    rel_path: str,
    source: str,
    *,
    added: set[int] | None = None,
    config: dict | None = None,
) -> tuple[list[CheckResult], list[CheckResult]]:
    """Scan one Python file's source. Returns ``(hard_fails, findings)``.

    ``added=None`` scans the whole file (a new file); otherwise only nodes/lines in the
    added set are reported (a modified file). Pure: no filesystem/git access.
    """
    cfg = config if config is not None else _code_gate_config()
    # `or []`: an emptied YAML section parses to None — it means "nothing to flag
    # in this category", never a crash.
    vocab = [v.lower() for v in cfg.get("hard_fail_vocabulary") or []]
    finding_vocab = [v.lower() for v in cfg.get("finding_vocabulary") or []]
    hard_code_patterns = list(cfg.get("hard_fail_code_patterns") or [])
    # `finding_code_patterns` is dual-purpose: an entry naming a built-in detector
    # switches it on; any other entry is a dotted code pattern matched like the hard
    # tier but recorded as a finding. Which list a pattern sits in decides its
    # severity — e.g. RNG demoted to a co-lead-judged finding (Monte-Carlo tools
    # need randomness, 2026-07-16).
    finding_cfg = set(cfg.get("finding_code_patterns") or [])
    finding_detectors = finding_cfg & _FINDING_DETECTORS
    finding_code_patterns = sorted(finding_cfg - _FINDING_DETECTORS)

    hard: list[CheckResult] = []
    findings: list[CheckResult] = []

    def _hard(name: str, lineno: int, detail: str) -> None:
        hard.append(CheckResult(name=name, layer="A", passed=False, detail=f"{rel_path}:{lineno} — {detail}"))

    def _find(name: str, lineno: int, detail: str) -> None:
        findings.append(CheckResult(name=name, layer="A", passed=True, detail=f"{rel_path}:{lineno} — {detail}"))

    # ── Vocabulary: scan comment / docstring / string-literal TEXT ──────────────
    seen_vocab: set[tuple[int, str]] = set()

    def _scan_text(text: str, base_line: int, span: range | None = None) -> None:
        # A string constant is in scope when any physical line it spans was added, and is then
        # scanned whole: its value's own line breaks (a `\n` escape, a form feed) are not git's
        # lines, so mapping them onto line numbers let added text escape (B3c-1 review 25).
        if span is not None and added is not None and not any(line in added for line in span):
            return
        for offset, raw in enumerate(text.splitlines()):
            lineno = base_line + offset if span is None else span.start
            if span is None and not _in_scope(lineno, added):
                continue
            low = raw.lower()
            for phrase in _match_vocabulary(low, vocab):
                key = (lineno, phrase)
                if key not in seen_vocab:
                    seen_vocab.add(key)
                    if _negated(low, phrase):
                        _find("no_fabrication.vocabulary_finding", lineno,
                              f"banned phrase {phrase!r} inside a negation (recorded, not a "
                              "hard-fail)")
                    else:
                        _hard("no_fabrication.vocabulary", lineno, f"banned phrase {phrase!r}")
            for phrase in _match_vocabulary(low, finding_vocab):
                key = (lineno, phrase)
                if key not in seen_vocab:
                    seen_vocab.add(key)
                    _find("no_fabrication.vocabulary_finding", lineno,
                          f"incompleteness marker {phrase!r} (recorded, not a hard-fail)")

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        _hard("no_fabrication.syntax", exc.lineno or 0, f"file does not parse: {exc.msg}")
        return hard, findings

    # Comments come from the raw text (AST drops them); strings/docstrings from the AST.
    # Lines as git counts them (`\n` only): `splitlines` also breaks on form feeds, `\r`, U+2028…
    for offset, raw in enumerate(source.split("\n")):
        lineno = offset + 1
        if "#" in raw:
            # Only the comment portion (cheap heuristic: text after the last # that is
            # not inside an obvious string is good enough for a vocabulary scan).
            comment = raw[raw.index("#") :]
            # One unit on git's line: a form feed or U+2028 inside it is not a line break there.
            _scan_text(comment, lineno, range(lineno, lineno + 1))

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            start = getattr(node, "lineno", 0)
            value = node.value if isinstance(node.value, str) else node.value.decode("utf-8", "replace")
            _scan_text(value, start, range(start, (getattr(node, "end_lineno", None) or start) + 1))

    # ── Code patterns (hard + finding tiers) + literal-array findings + placeholder bodies (AST) ──
    pattern_lines: set[int] = set()  # one pattern report per line (nested attrs would double up)
    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", None)
        # In scope when any line the node spans was added — not only its first: an added
        # continuation line (`.random.normal(x)`) or a function body changed under an unchanged
        # `def` line escaped otherwise (B3c-1 review 28).
        if lineno is None or not _touches(node, added):
            continue

        if isinstance(node, (ast.Attribute, ast.Name)) and lineno not in pattern_lines:
            dotted = _dotted_name(node) if isinstance(node, ast.Attribute) else node.id
            for pat in hard_code_patterns:
                if _matches_code_pattern(dotted, pat):
                    pattern_lines.add(lineno)
                    _hard("no_fabrication.code_pattern", lineno, f"banned code pattern ({dotted})")
                    break
            else:
                for pat in finding_code_patterns:
                    if _matches_code_pattern(dotted, pat):
                        pattern_lines.add(lineno)
                        _find("no_fabrication.code_pattern_finding", lineno,
                              f"flagged code pattern ({dotted}) — the co-lead judges intent")
                        break

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_placeholder_body(node) and (
            _in_scope(lineno, added) or any(_touches(stmt, added) for stmt in _body_without_docstring(node.body))
        ):
            # The `def` line or the body itself changed — never a pre-existing placeholder flagged
            # because some other line of a long function was edited.
            _hard("no_fabrication.placeholder_body", lineno, f"function {node.name!r} has a placeholder body")

        # Tier-3 findings
        if "literal_array_return" in finding_detectors and isinstance(node, ast.Return):
            if node.value is not None and _is_numeric_literal_seq(node.value):
                _find("finding.literal_array_return", lineno, "returns a numeric-literal array")
        if isinstance(node, ast.Call):
            fname = _dotted_name(node.func)
            if "literal_array_plot" in finding_detectors and fname.split(".")[-1] in {"plot", "scatter", "errorbar"}:
                if any(_is_numeric_literal_seq(a) for a in node.args):
                    _find("finding.literal_array_plot", lineno, f"numeric literals plotted via {fname}")
            if "literal_array_dataframe" in finding_detectors and fname.split(".")[-1] == "DataFrame":
                for a in node.args:
                    if isinstance(a, ast.Dict) and any(_is_numeric_literal_seq(v) for v in a.values):
                        _find("finding.literal_array_dataframe", lineno, "DataFrame built from numeric literals")

    return hard, findings


def scan_text_source(
    rel_path: str,
    source: str,
    *,
    added: set[int] | None = None,
    config: dict | None = None,
) -> tuple[list[CheckResult], list[CheckResult]]:
    """Vocabulary-only no-fabrication scan for a **non-Python text** file (e.g. a shell
    reduction script). Returns ``(hard_fails, findings)`` — hard-fails from the banned
    vocabulary, findings from the Tier-3 ``finding_vocabulary`` (incompleteness markers).

    There is no AST, so the RNG / placeholder-body / literal-array / provenance checks
    (all Python concepts) do not apply; the vocabulary scans do, run over every physical
    line (a shell file has no cheap comment/string boundary to narrow to). ``added`` scoping
    matches :func:`scan_python_source`. Pure.
    """
    cfg = config if config is not None else _code_gate_config()
    vocab = [v.lower() for v in cfg.get("hard_fail_vocabulary") or []]
    finding_vocab = [v.lower() for v in cfg.get("finding_vocabulary") or []]

    hard: list[CheckResult] = []
    findings: list[CheckResult] = []
    seen: set[tuple[int, str]] = set()
    for lineno, raw in enumerate(source.split("\n"), 1):  # git's lines (`\n` only)
        if not _in_scope(lineno, added):
            continue
        low = raw.lower()
        for phrase in _match_vocabulary(low, vocab):
            key = (lineno, phrase)
            if key not in seen:
                seen.add(key)
                if _negated(low, phrase):
                    findings.append(CheckResult(
                        name="no_fabrication.vocabulary_finding", layer="A", passed=True,
                        detail=f"{rel_path}:{lineno} — banned phrase {phrase!r} inside a "
                               "negation (recorded, not a hard-fail)",
                    ))
                else:
                    hard.append(CheckResult(
                        name="no_fabrication.vocabulary", layer="A", passed=False,
                        detail=f"{rel_path}:{lineno} — banned phrase {phrase!r}",
                    ))
        for phrase in _match_vocabulary(low, finding_vocab):
            key = (lineno, phrase)
            if key not in seen:
                seen.add(key)
                findings.append(CheckResult(
                    name="no_fabrication.vocabulary_finding", layer="A", passed=True,
                    detail=f"{rel_path}:{lineno} — incompleteness marker {phrase!r} (recorded, not a hard-fail)",
                ))
    return hard, findings


# ----------------------------------------------------------------------------
# Layer A.2 — provenance (pure, AST): the figure dicts a tool returns match FigureRef
# ----------------------------------------------------------------------------
#
# The runtime contract (prompts/coder.md): a tool returns a dict whose top-level "figures" is a list
# of plain dicts, each validated into a `FigureRef` by `runner.parse_tool_figures`; an invalid entry
# is dropped there. This check fails, at the gate, the entries the runtime would drop and that are
# visible in the source: a literal dict (or `dict(...)` call) reached from a "figures" value within
# one function — inline, through a list/comprehension, through a name the function builds with
# `append`/`extend`/`+=`, or through a name bound to a dict. The keys and literal values are judged
# against `FigureRef` itself, so the check follows the schema. A figure assembled elsewhere (a helper
# function, `update`, `**` spread) is outside the check; the runtime still drops it if malformed.


@lru_cache(maxsize=1)
def _figure_contract() -> tuple[frozenset[str], frozenset[str], dict]:
    """``(required keys, allowed keys, per-key validators)`` read off ``FigureRef``."""
    from typing import Annotated

    from pydantic import TypeAdapter

    from auto_research.schemas.figures import FigureRef

    fields = FigureRef.model_fields
    required = frozenset(k for k, f in fields.items() if f.is_required())
    adapters = {
        k: TypeAdapter(Annotated[(f.annotation, *f.metadata)] if f.metadata else f.annotation)
        for k, f in fields.items()
    }
    return required, frozenset(fields), adapters


def _touches(node: ast.AST, added: set[int] | None) -> bool:
    """Whether any line of ``node`` is in the diff's added lines (all lines when ``added`` is None)."""
    if added is None:
        return True
    first = getattr(node, "lineno", 0)
    last = getattr(node, "end_lineno", first) or first
    return any(n in added for n in range(first, last + 1))


def _figures_values(fn: ast.AST) -> list[ast.expr]:
    """Every expression one function places under a ``"figures"`` key."""
    out: list[ast.expr] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Dict):
            out.extend(v for k, v in zip(node.keys, node.values)
                       if isinstance(k, ast.Constant) and k.value == "figures")
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if (isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
                        and t.slice.value == "figures"):
                    out.append(node.value)
        elif isinstance(node, ast.Call) and _dotted_name(node.func) == "dict":
            out.extend(kw.value for kw in node.keywords if kw.arg == "figures")
    return out


def _bindings(fn: ast.AST, name: str) -> tuple[list[ast.expr], list[ast.expr], set[str]]:
    """What one function binds to ``name``: ``(assigned values, appended elements, subscript-set keys)``."""
    assigned: list[ast.expr] = []
    elements: list[ast.expr] = []
    keys: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name) and t.id == name:
                    assigned.append(node.value)
                elif (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                        and t.value.id == name and isinstance(t.slice, ast.Constant)
                        and isinstance(t.slice.value, str)):
                    keys.add(t.slice.value)
        elif (isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name)
                and node.target.id == name):
            assigned.append(node.value)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == name):
            if node.func.attr == "append" and node.args:
                elements.append(node.args[0])
            elif node.func.attr == "insert" and len(node.args) == 2:
                elements.append(node.args[1])
            elif node.func.attr == "extend" and node.args:
                assigned.append(node.args[0])
    return assigned, elements, keys


def _list_elements(fn: ast.AST, value: ast.expr, rel: str, added, out: list[CheckResult]) -> list[ast.expr]:
    """The figure entries a ``"figures"`` value holds, failing a literal that is not a list."""
    if isinstance(value, (ast.List, ast.Tuple)):
        return list(value.elts)
    if isinstance(value, ast.ListComp):
        return [value.elt]
    if isinstance(value, ast.Name):
        assigned, elements, _keys = _bindings(fn, value.id)
        for v in assigned:
            if isinstance(v, ast.Name):
                continue
            elements.extend(_list_elements(fn, v, rel, added, out))
        return elements
    kind = {ast.Dict: "a dict", ast.DictComp: "a dict", ast.Set: "a set", ast.SetComp: "a set",
            ast.JoinedStr: "a string"}.get(type(value))
    if kind is None and isinstance(value, ast.Constant) and value.value is not None:
        kind = f"a {type(value.value).__name__}"
    if kind and _touches(value, added):
        out.append(CheckResult(
            name="provenance.figure_shape", layer="A", passed=False,
            detail=(f"{rel}:{value.lineno} — 'figures' is {kind}; return it as a list of figure "
                    "dicts, one per PNG written"),
        ))
    return []


def _check_figure_entry(fn: ast.AST, entry: ast.expr, rel: str, added, out: list[CheckResult]) -> None:
    """Judge one figure entry against ``FigureRef``: a dict with exactly the schema's keys."""
    required, allowed, adapters = _figure_contract()
    extra_keys: set[str] = set()
    if isinstance(entry, ast.Name):
        assigned, _elements, extra_keys = _bindings(fn, entry.id)
        dicts = [v for v in assigned if isinstance(v, (ast.Dict, ast.Call))]
        if not dicts:
            return
        for d in dicts:
            _check_figure_dict(d, extra_keys, rel, added, out, required, allowed, adapters)
        return
    if isinstance(entry, (ast.Dict, ast.Call)):
        _check_figure_dict(entry, extra_keys, rel, added, out, required, allowed, adapters)
        return
    if isinstance(entry, (ast.Constant, ast.JoinedStr, ast.List, ast.Tuple)) and _touches(entry, added):
        kind = "a string" if isinstance(entry, ast.JoinedStr) else (
            "a list" if isinstance(entry, (ast.List, ast.Tuple)) else f"a {type(entry.value).__name__}")
        out.append(CheckResult(
            name="provenance.figure_shape", layer="A", passed=False,
            detail=(f"{rel}:{entry.lineno} — a figure entry is {kind}; make each entry a dict with "
                    f"the keys {sorted(required)}"),
        ))


def _check_figure_dict(node, set_keys, rel, added, out, required, allowed, adapters) -> None:
    """Judge one literal figure dict (or ``dict(...)`` call): keys, then literal values."""
    if isinstance(node, ast.Call):
        if _dotted_name(node.func) != "dict" or node.args:
            return
        items = [(kw.arg, kw.value) for kw in node.keywords]
    else:
        items = [(k.value if isinstance(k, ast.Constant) else None, v)
                 for k, v in zip(node.keys, node.values)]
    if not _touches(node, added):
        return
    keys = {k for k, _v in items if isinstance(k, str)} | set_keys
    opaque = any(not isinstance(k, str) for k, _v in items)   # a ** spread or a computed key
    problems: list[str] = []
    missing = set() if opaque else required - keys
    if missing:
        problems.append(f"missing {sorted(missing)}")
    extra = keys - allowed
    if extra:
        problems.append(f"keys FigureRef rejects {sorted(extra)}")
    for k, v in items:
        if k in adapters and isinstance(v, ast.Constant):
            try:
                adapters[k].validate_python(v.value)
            except Exception as exc:  # noqa: BLE001 — pydantic ValidationError, reported by its message
                msg = exc.errors()[0]["msg"] if hasattr(exc, "errors") else str(exc)
                problems.append(f"{k}={v.value!r} invalid ({msg})")
    if problems:
        out.append(CheckResult(
            name="provenance.figure_shape", layer="A", passed=False,
            detail=(f"{rel}:{node.lineno} — figure dict {'; '.join(problems)}. The runtime drops "
                    f"this figure; give each figure exactly the keys {sorted(required)}"
                    + (f" (optional: {sorted(allowed - required)})" if allowed - required else "")),
        ))


def scan_figure_shape(rel_path: str, source: str, *, added: set[int] | None = None) -> list[CheckResult]:
    """Fail each figure a tool returns that ``FigureRef`` would reject, where the source shows it
    (§7/§9.4): a ``"figures"`` value that is not a list, an entry that is not a dict, a dict with a
    missing or extra key, or a literal value the schema refuses. Vacuously passes when the file
    returns no figures. Scoped to the diff's added lines, like every other scan."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    out: list[CheckResult] = []
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for fn in functions or [tree]:
        for value in _figures_values(fn):
            for entry in _list_elements(fn, value, rel_path, added, out):
                _check_figure_entry(fn, entry, rel_path, added, out)
    # A nested function is walked from its parent too; report each problem once.
    return list({c.detail: c for c in out}.values())


# ----------------------------------------------------------------------------
# Layer A.3 — structural checks (filesystem)
# ----------------------------------------------------------------------------

_TEST_RE = re.compile(r"(^|/)(test_[^/]+|[^/]+_test)\.py$")


def check_structural(
    worktree: Path,
    tool_spec: ToolSpec,
    targets: dict[Path, set[int] | None],
    all_changes: list[str] | None = None,
    *,
    target: ToolkitContract | None = None,
) -> list[CheckResult]:
    """The CI pipeline's change-scope and structural checks of the change in ``worktree`` to the
    toolkit ``target`` (:func:`_target`)."""
    target = _target(target)
    out: list[CheckResult] = []
    rels = [str(p.relative_to(worktree)) for p in targets]

    # (a) changes_allowed — the gate's third job, beside the no-fabrication scan and the double
    # pytest run (§9.4). An **explicit allow-list**: a change is permitted only under a
    # ``*_utils`` package, which is the layout `prompts/coder.md` already teaches and §9.2
    # specifies. Everything else is rejected and named, a hand-built package outside the glob
    # included: it is human + build-agent work (CLAUDE.md §3), never the runtime coder's, and a
    # review that asks for a change inside it is a message to the lead.
    #
    # Computed over `collect_all_changes`, NOT over `targets`: the old check filtered its input
    # through the very pattern it then tested, so it could not fail for any input (F2). An
    # allow-list is also why a deny-list of protected packages was rejected — that would have left
    # toolkit-root files and any future package not ending in `_utils` silently dropped, which is
    # the shape whose cause went unidentified in slot 5.
    #
    # `run_gate` enumerates once, before Layer B executes, so an artifact a tool's own test writes
    # into the worktree cannot trip this in the same run.
    changes = collect_all_changes(worktree) if all_changes is None else all_changes
    # A link among the changes (or a folder on its path replaced by one) would let the scans read,
    # and Layer B import, files outside the worktree that are never staged.
    # A folder entry is a nested repository (git lists one as `dir/`): its files are run by the
    # tests but never scanned, shown or committed.
    stray = [r for r in changes if not _gated(r, target) or r.endswith("/") or _through_link(worktree, r)]
    stray += [r for r in untracked_ignore_files(worktree) if r not in stray]
    out.append(CheckResult(
        name="structural.changes_allowed", layer="A", passed=not stray,
        detail="" if not stray else (
            f"changes outside a package ({target.package_glob}) or an environment definition: "
            f"{stray}. Toolkit code lives in <package>/{{lib,skills,tests}}; an environment in "
            "envs/<name>/{env.yaml,env.lock,env.pip,activate.sh,boot.py}. Anything else — the "
            "catalog writer, repo-root files, scratch — belongs to the lead: message the lead "
            "(message to='lead') about it."
        ),
    ))
    # (a') toolkits_apart — no package or environment of the change takes a name another declared
    # toolkit holds: both would be one import name on a unit's PYTHONPATH, and `ar-<name>` is one
    # prefix for every toolkit (the launch refuses the same, `toolkit_contract.check_toolkit_contract`).
    shared = shared_folders([target.model_copy(update={"root": worktree}),
                             *(c for c in toolkits() if c.name != target.name)])
    out.append(CheckResult(
        name="structural.toolkits_apart", layer="A", passed=not shared,
        detail="" if not shared else (
            f"{'; '.join(shared)}. Each package and envs/<name> of {target.name} takes a name no other "
            "declared toolkit holds: give yours a name of its own."
        ),
    ))
    out.extend(check_env_definitions(
        worktree, changes, _touched_packages(worktree, targets, target), tool_spec.target_domain,
        target=target,
    ))

    # (b) a test file exists among the changes (untested tool is not mergeable, §9.4).
    has_test = any(_TEST_RE.search(r) for r in rels)
    out.append(CheckResult(
        name="structural.test_present", layer="A", passed=has_test,
        detail="" if has_test else "no test_*.py / *_test.py added for the tool",
    ))

    # (c) a TOOL_MANIFEST entry for the tool exists in one of the packages the changeset
    #     actually touched — derived from the diff, never from the brief's advisory
    #     ``target_domain`` (a descriptive value there once built a nonexistent manifest path
    #     and rejected forever with a misleading "no entry" message, [A12]). Searching the
    #     touched packages keeps ``fix_existing`` working (a lib-only fix still touches its
    #     package, whose existing entry is found) and stays tight (a name that collides with a
    #     tool in an *untouched* package cannot false-pass).
    name = tool_spec.proposed_tool_name
    packages = _touched_packages(worktree, targets, target)
    found = False
    key_report: list[str] = []
    for pkg_name, pkg_root in packages.items():
        manifest = pkg_root / "skills" / "__init__.py"
        keys = _manifest_keys(manifest.read_text(encoding="utf-8")) if manifest.is_file() else []
        if any(k == name or k.endswith("." + name) for k in keys):
            found = True
        key_report.append(f"{pkg_name}: {sorted(keys) if keys else 'no skills/__init__.py TOOL_MANIFEST'}")
    detail = "" if found else (
        f"no TOOL_MANIFEST entry for {name!r} in any touched package "
        f"[{'; '.join(key_report) if key_report else 'no package touched'}]"
    )
    out.append(CheckResult(
        name="structural.tool_manifest_entry", layer="A", passed=found, detail=detail,
    ))
    # Every key of a touched package reads `<toolkit name>.<package>.<tool>` (the toolkit contract):
    # the registry serves no other key, and the next launch refuses one.
    wrong = [why for pkg_name, pkg_root in packages.items()
             if (pkg_root / "skills" / "__init__.py").is_file()
             for key in _manifest_keys((pkg_root / "skills" / "__init__.py").read_text(encoding="utf-8"))
             if (why := target.key_problem(key, pkg_name))]
    out.append(CheckResult(
        name="structural.manifest_keys", layer="A", passed=not wrong,
        detail="" if not wrong else "manifest keys outside the toolkit's naming: " + "; ".join(wrong),
    ))
    # The gate and the registry read the manifest as one literal (``registry.manifest_literal``); the
    # REPL imports the package: the two agree only when nothing else binds or changes it. A package's tests/ run in their own process
    # and are exempt; every other source is the package's.
    rebound = [why for path in targets
               if str(path).endswith(".py") and Path(path.relative_to(worktree)).parts[1:2] != ("tests",)
               for why in manifest_rebinding(str(path.relative_to(worktree)),
                                              path.read_bytes().decode("utf-8", "replace"))]
    out.append(CheckResult(
        name="structural.manifest_literal", layer="A", passed=not rebound,
        detail="" if not rebound else (
            "; ".join(rebound) + ". The manifest is one dict literal, TOOL_MANIFEST = {...}, in "
            "<package>/skills/__init__.py, which <package>/__init__.py re-exports with "
            "`from .skills import TOOL_MANIFEST`; write every entry inside that literal."
        ),
    ))

    # (d) every argument of every tool in a touched package declares its kind (and an optional
    #     parameter its default; a writing tool its stores and algorithm version): the input
    #     validator refuses a call it cannot check, so a tool committed without them could never
    #     run (``provenance.inputs.spec_problems``).
    from auto_research.provenance.inputs import spec_problems

    unchecked: list[str] = []
    for pkg_name, pkg_root in packages.items():
        manifest = pkg_root / "skills" / "__init__.py"
        if not manifest.is_file():
            continue
        entries = manifest_literal(manifest.read_text(encoding="utf-8"))
        if entries is None:
            unchecked.append(f"{pkg_name}: TOOL_MANIFEST is not a pure-data dict literal")
            continue
        for tool, spec in entries.items():
            unchecked.extend(spec_problems(str(tool), spec))
    # A `writes`/`reads` store the configuration does not declare could never be reached (main's ruling B).
    from auto_research.store import ci
    from auto_research.store import config as store_config

    try:
        configured = [s.name for s in store_config.stores(_orchestration_config())]
    except ValueError:
        configured = []
    unchecked.extend(ci.undeclared_store_names(worktree, packages, configured))
    out.append(_return_roles(worktree, targets, packages))
    out.append(CheckResult(
        name="structural.argument_kinds", layer="A", passed=not unchecked,
        detail="" if not unchecked else (
            "; ".join(unchecked) + ". Each args_schema property declares \"kind\": \"data\" (another "
            "tool's output, passed by reference), \"parameter\" (a number that changes the science; "
            "an optional one declares \"default\"), \"path\", \"setting\", \"output\" (where the "
            "tool writes what it returns, with its \"shape\": folder, file or prefix), or \"record\" "
            "(an object in a store, {\"store\", \"bucket\", \"key\"[, \"version_id\"]}). A tool that creates "
            "products in a store lists those stores under \"writes\" and declares its "
            "\"algorithm_version\"; one that reads a store without a record argument lists it under \"reads\"."
        ),
    ))
    return out


def _return_roles(worktree: Path, targets: dict[Path, set[int] | None], packages: dict[str, Path]) -> CheckResult:
    """``structural.return_roles`` (value boxes 2.6): every new or changed tool
    (``returns.watched_tools``) declares ``returns``, with its ``$stdout`` and, when it has an output
    argument, its ``$products``; or ``"navigation"`` for a listing. The form of every tool's
    ``returns`` is ``structural.argument_kinds``' (``spec_problems``)."""
    from auto_research.provenance.inputs import NAVIGATION, RETURNS_KEY, declared_kinds

    watched = returns.watched_tools(worktree, targets, partial(_head_file, worktree))
    problems: list[str] = []
    for pkg_root in packages.values():
        manifest = pkg_root / "skills" / "__init__.py"
        entries = manifest_literal(manifest.read_text(encoding="utf-8")) if manifest.is_file() else None
        for tool, spec in (entries or {}).items():
            if str(tool) not in watched or not isinstance(spec, dict):
                continue
            declared = spec.get(RETURNS_KEY)
            schema = spec.get("args_schema")
            kinds = declared_kinds(schema if isinstance(schema, dict) and isinstance(schema.get("properties"), dict)
                                   else None)
            if declared is None:
                problems.append(f"{tool} declares no \"{RETURNS_KEY}\"")
            elif declared != NAVIGATION and isinstance(declared, dict):
                if "$stdout" not in declared:
                    problems.append(f"{tool}'s \"{RETURNS_KEY}\" names no \"$stdout\"")
                if "output" in kinds.values() and "$products" not in declared:
                    problems.append(f"{tool} has an output argument and its \"{RETURNS_KEY}\" names no \"$products\"")
    return CheckResult(
        name="structural.return_roles", layer="A", passed=not problems,
        detail="" if not problems else (
            "; ".join(problems) + ". Each new or changed tool declares \"returns\" on its manifest entry: "
            "each returned key as a JSON pointer (\"/fit_stat\"; a segment * matches any key or index) with "
            "its role, \"measured\" (computed from the data), \"constant\" (fixed by the code) or "
            "{\"role\": \"echo\", \"of\": \"<argument>\"} (a copy of an argument, or computed from the "
            "arguments alone); \"$stdout\", the printed text, \"measured\" when it states values computed "
            "from the data, else \"log\"; \"$products\", the declared products' text, the same way, when the "
            "tool has an output argument. A tool whose whole output is a listing declares \"returns\": "
            "\"navigation\"."
        ),
    )


def untracked_ignore_files(worktree: Path) -> list[str]:
    """Every ``.gitignore`` git does not track: written during the attempt, and able to hide
    anything — itself included — from every check (a self-ignoring ``json/.gitignore`` hid a
    ``json`` package that shadowed the standard library for every worker, B3c-1 review 16). The
    ones pytest writes inside its own ``.pytest_cache`` (not an importable name) are left alone."""
    # Ignored or not: one that does not ignore itself hides the rest just the same.
    raw = (_git(worktree, "ls-files", "-o", "-i", "--exclude-standard", "-z")
           + "\0" + _git(worktree, "ls-files", "-o", "--exclude-standard", "-z"))
    # `.gitattributes` too: an untracked one changes how the reset itself checks files out (an
    # encoding attribute left a file re-encoded after the reset, B3c-1 review 24).
    return sorted({rel for rel in raw.split("\0")
                   if rel and Path(rel).name in (".gitignore", ".gitattributes")
                   and ".pytest_cache" not in Path(rel).parts})


def changeset_manifest(worktree: Path, target: ToolkitContract | None = None) -> dict[str, str]:
    """``{path: sha256 | "deleted"}`` for every gated file the changeset holds — what a commit
    would stage. Recorded on the gate report, compared again before the commit. ``target``: the
    toolkit whose packages count (:func:`_target`)."""
    target = _target(target)
    out = {}
    for path in collect_targets(worktree, target):
        rel = str(path.relative_to(worktree))
        if not _interpreter_cache(rel):
            out[rel] = _entry(path)
    out.update({rel: "deleted" for rel in collect_deleted(worktree, target)})
    return out


def _entry(path: Path) -> str:
    """A judged file's identity: ``<mode>:<sha256>`` of the file itself (a link is ``link:<target>``,
    so a file swapped for a link to identical bytes, or made executable, no longer matches)."""
    import stat

    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        return f"link:{os.readlink(path)}"
    return f"{stat.S_IMODE(info.st_mode):o}:{hashlib.sha256(path.read_bytes()).hexdigest()}"


def _export_judged(worktree: Path, manifest: dict[str, str], dest: Path, *, base: str = "HEAD") -> None:
    """A clean tree for Layer B: the commit's parent (``HEAD``) plus exactly the judged files, each
    checked against its manifest entry. Nothing else in the worktree — an ignored file, a stray
    ``.pyc``, a self-ignoring ``.gitignore`` — can be imported by the tests, so what they ran is what
    the commit holds. ``HEAD`` is written from its raw objects (``ls-tree`` + ``cat-file``), never
    through ``git archive``, whose ``.gitattributes`` handling (``export-ignore``, ``export-subst``)
    would make the tested tree differ from the committed one. Raises ``ValueError`` when a judged
    file no longer matches."""
    listing = subprocess.run(["git", "-C", str(worktree), "ls-tree", "-r", "-z", "--full-tree", base],
                             capture_output=True, check=True, timeout=300).stdout.decode("utf-8", "surrogateescape")
    entries = []
    for row in filter(None, listing.split("\0")):
        meta, rel = row.split("\t", 1)
        mode, kind, sha = meta.split()
        if kind == "blob":
            entries.append((mode, sha, rel))
    batch = subprocess.run(["git", "-C", str(worktree), "cat-file", "--batch"],
                           input="".join(f"{sha}\n" for _m, sha, _r in entries).encode(),
                           capture_output=True, check=True, timeout=300).stdout
    dest.mkdir(parents=True)
    offset = 0
    for mode, _sha, rel in entries:
        header_end = batch.index(b"\n", offset)
        header = batch[offset:header_end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise ValueError(f"HEAD object for {rel} is unreadable ({b' '.join(header).decode(errors='replace')})")
        size = int(header[2])
        body = batch[header_end + 1: header_end + 1 + size]
        offset = header_end + 1 + size + 1
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if mode == "120000":
            os.symlink(body.decode("utf-8", "surrogateescape"), target)
        else:
            target.write_bytes(body)
            target.chmod(0o755 if mode == "100755" else 0o644)
    import stat

    for rel, entry in sorted(manifest.items(), key=lambda kv: kv[1] != "deleted"):  # deletions first
        target = dest / rel
        if entry == "deleted":
            if target.is_symlink() or target.is_file():  # HEAD holds blobs and links only
                target.unlink()
            continue
        # As `git add` sees it: a committed link on the way is replaced by a real folder, so a
        # write never follows one out of the export (B3c-1 review 6).
        walk = dest
        for part in Path(rel).parts[:-1]:
            walk = walk / part
            if walk.is_symlink():
                walk.unlink()
            walk.mkdir(exist_ok=True)
        if target.is_symlink():
            target.unlink()
        elif target.is_dir():  # a folder replaced by a file: its files were all deleted above
            target.rmdir()
        # Hash the bytes actually copied (one read), with the source's mode: what was judged.
        fd = os.open(worktree / rel, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            data = handle.read() if stat.S_ISREG(info.st_mode) else b""
        if f"{stat.S_IMODE(info.st_mode):o}:{hashlib.sha256(data).hexdigest()}" != entry:
            raise ValueError(f"{rel} changed while the gate ran")
        target.write_bytes(data)
        target.chmod(int(entry.split(":", 1)[0], 8))

def _interpreter_cache(rel: str) -> bool:
    """Bytecode Python writes into ``__pycache__`` beside the code it imports: regenerated, never
    authored. Anything else — a ``.py`` placed in ``__pycache__``, a sourceless ``.pyc`` beside the
    code — is a judged file like any other (and the binary check fails a ``.pyc``)."""
    return "__pycache__" in Path(rel).parts and rel.endswith((".pyc", ".pyo"))


def _through_link(worktree: Path, rel: str) -> bool:
    """Whether ``rel``, or any folder on its way inside ``worktree``, is a symbolic link."""
    path = worktree
    for part in Path(rel).parts:
        path = path / part
        if path.is_symlink():
            return True
    return False


def check_env_definitions(
    worktree: Path, changes: list[str], packages: dict[str, Path], target_domain: str | None = None,
    *, target: ToolkitContract | None = None,
) -> list[CheckResult]:
    """Each environment definition the changeset touches must validate (``env_build.validate``:
    conda-forge explicit lock with checksums, hash-pinned pip wheels, a human base that exists,
    externals only from the human's declared list) and must ship with a package that runs in it:
    a touched package whose ``tool_config.yaml`` names it (``env: <name>``). One result per
    definition; none when the changeset touches no definition. ``target``: the toolkit judged
    (:func:`_target`)."""
    from auto_research.env import declared_externals, human_environments

    target = _target(target)
    from auto_research.sandbox.env_build import validate

    names = sorted({m.group(1) for r in changes if (m := re.match(r"^envs/([^/]+)/", r))})
    # Every package this session works on that names an environment must resolve to a
    # definition: the brief's target package, and every package the changeset touches.
    naming = dict(packages)
    if target_domain and target.is_package(target_domain) and (worktree / target_domain).is_dir():
        naming.setdefault(target_domain, worktree / target_domain)
    from auto_research.sandbox.env_build import _NAME

    users = {pkg: _package_env(root) for pkg, root in naming.items()}
    out = []
    # A name, not a path: `../x`, `/abs`, `x/` resolve nowhere a definition may live.
    unresolved = {pkg: env for pkg, env in users.items() if env is not None and (
        not _NAME.fullmatch(env) or not (worktree / "envs" / env / "env.yaml").is_file())}
    if unresolved or any(env is not None for env in users.values()):
        out.append(CheckResult(
            name="structural.env_resolves", layer="A", passed=not unresolved,
            detail="" if not unresolved else "; ".join(
                (f"{pkg}/tool_config.yaml names env {env!r}, but envs/{env}/env.yaml does not exist: "
                 "write the definition there, or correct the name")
                if _NAME.fullmatch(env) else
                (f"{pkg}/tool_config.yaml names env {env!r}, which is not an env name: give the "
                 "folder name under envs/ (lowercase letters, digits, '_' and '-')")
                for pkg, env in sorted(unresolved.items(), key=lambda kv: kv[0])
            ),
        ))
    if not names:
        return out
    bases = human_environments()
    externals = declared_externals()
    for name in names:
        if not (worktree / "envs" / name).exists():
            # A deleted definition (B3c-4 drops its build from the catalogue at commit): fine
            # unless a package anywhere in the toolkit still runs in it.
            # A package naming none runs in the toolkit's default environment, as a unit's REPL and
            # shell do: that definition stays.
            default = target.default_env
            still = [p for p in target.packages(worktree) if (_package_env(worktree / p) or default) == name]
            detail = "" if not still else (f"envs/{name} is deleted but {', '.join(still)} still name it "
                                           "in tool_config.yaml: point them at another env, or keep it.")
            if name == default:
                detail = (f"envs/{name} is the toolkit's default environment: a unit's REPL and shell, and "
                          "every package naming no environment, run in it. Keep it, and change it in place.")
            out.append(CheckResult(
                name=f"structural.env_definition.{name}", layer="A", passed=not detail, detail=detail,
            ))
            continue
        problems = validate(worktree / "envs" / name, base_envs=bases, externals=externals)
        if name not in {env or target.default_env for env in users.values()}:
            problems.append(
                (f"envs/{name} is the toolkit's default environment, and no touched package runs in it: "
                 "change it together with a package that runs in it (one whose tool_config.yaml names "
                 "no env), so that package's tests run in the changed definition.")
                if name == target.default_env else
                (f"no touched package names envs/{name}: add `env: {name}` to the tool_config.yaml "
                 "of the package whose tools run in it, so its tests run there.")
            )
        out.append(CheckResult(
            name=f"structural.env_definition.{name}", layer="A", passed=not problems,
            detail="" if not problems else "; ".join(problems),
        ))
    return out


def _package_env(package_root: Path) -> str | None:
    """The environment a package's ``tool_config.yaml`` names (``env:``), or ``None``."""
    path = package_root / "tool_config.yaml"
    if not path.is_file():
        return None
    try:
        data = load_yaml(path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 — a malformed config fails resolution, visibly
        return "<tool_config.yaml does not parse>"
    if not isinstance(data, dict) or data.get("env") is None:
        return None
    env = data["env"]
    return env if isinstance(env, str) else repr(env)  # a non-name fails resolution, visibly


def _manifest_keys(source: str) -> list[str]:
    """Extract the string keys of the ``TOOL_MANIFEST`` dict literal (pure-data, §9.2).

    Accepts both a plain assignment (``TOOL_MANIFEST = {...}`` → ``ast.Assign``) and an
    annotated one (``TOOL_MANIFEST: dict = {...}`` → ``ast.AnnAssign``). The annotated form is
    what ``xspec_utils`` uses; matching only ``Assign`` would extract zero keys and make every
    extend-``xspec_utils`` tool's manifest entry invisible to the structural check.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        else:
            continue
        if "TOOL_MANIFEST" in names and isinstance(node.value, ast.Dict):
            return [k.value for k in node.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
    return []


# ----------------------------------------------------------------------------
# Layer B + determinism — run the tool's tests (injectable for deterministic tests)
# ----------------------------------------------------------------------------

# A test runner returns: {"results": list[CheckResult(layer="B")], "deterministic": bool,
#                         "determinism_detail": str}
# ``(worktree, test_paths)``; a group of tests whose package names an environment also gets
# ``environment=`` (B3c-2), and the default runner its group's ``returns_tools=``.
TestRunner = Callable[..., Awaitable[dict]]


def _layer_b_output_cap() -> int:
    """How much pytest output a Layer-B failure keeps (``orchestration.yaml``, default 100000).

    Read at call time, never captured at import, so the value a run used travels with that run.

    Was a hardcoded 2,000-character tail (N1). With a chatty science suite that window is
    *entirely* the warnings summary: measured live 2026-09-08 (slot 2), 119 warnings meant the
    kept text was the warnings block plus pytest's ``short test summary info``, so the failing
    test's **name** survived and every assertion and traceback was cut. The coder said so in its
    own words — it ran the single test, the whole file, and the whole file twice more in fresh
    copies, all green, and could not reproduce a failure it was never shown. That cost 3 h 28 m
    and $16.26, 43.7% of the run's wall clock, and two of the fourteen named quantities.
    """
    try:
        return int(_orchestration_config().get("gate_layer_b_output_cap", 100000))
    except (TypeError, ValueError):
        return 100000


def _bounded_pytest_output(out: str) -> str:
    """Bound pytest output for the report while keeping the parts a coder can act on (N1).

    Keeps the **head and the tail**, not the tail alone. pytest prints failure detail — the
    assertion and its traceback — *before* the warnings summary and the ``short test summary
    info`` line, so a pure tail window keeps the least useful end. That is exactly what happened
    live 2026-09-08 (slot 2): with 119 warnings the kept 2,000 characters were entirely the
    warnings block plus the FAILED line, so the coder had the test's name and nothing about why.
    It re-ran the suite four ways, all green, and reported that it could not reproduce a failure
    it was never shown — 3 h 28 m and $16.26, and two of the fourteen named quantities lost.

    Under the cap the output is returned whole; over it, two thirds from the front and one third
    from the back, with a marker naming what was dropped so nothing looks complete when it is not.
    """
    return _bounded_text(out, _layer_b_output_cap())


def _bounded_text(text: str, cap: int) -> str:
    """``text`` whole under ``cap``; over it, two thirds from the front and one third from the
    back, with a marker naming what was dropped."""
    if len(text) <= cap:
        return text
    head, tail = (cap * 2) // 3, cap // 3
    dropped = len(text) - head - tail
    return f"{text[:head]}\n\n[... {dropped} characters elided ...]\n\n{text[len(text) - tail:]}"


#: How many failing earlier tests ``layer_b.regression`` shows with their output; the rest are named.
_REGRESSION_SHOWN = 10


def _gate_data(target: ToolkitContract | None = None) -> dict:
    """The data sets the gate gives its test runs: the launch's pins of the toolkit ``target``'s
    ``ci.yaml`` data sets (``toolkit_contract.declared_data_sets``, ``{name: store.ci.DataPin}``; none
    outside a launch), seeded into a run's throwaway store on a test's request. ``target``: the
    pipeline's toolkit (``None`` only run by hand: ``toolkit_contract.pipeline_toolkit``)."""
    from auto_research.toolkit_contract import declared_data_sets, pipeline_toolkit

    return declared_data_sets(target if target is not None else pipeline_toolkit())


#: How a data test reads its data set, as a model reads it (the toolkit's ``seed`` fixture, storelib).
_DATA_HOWTO = ("takes the seed fixture, asks seed(data=\"<name>\") for the data set's whole product or "
               "seed(data=\"<name>\", paths=[...]) for some of its files, and reads what it gets by record "
               "through storelib")


def _junit_classes(junit_path: Path) -> dict[str, tuple[list[str], str, bool]]:
    """``{test_id: (data sets, skip reason, xfail)}`` for every test a ``--junitxml`` report holds, from
    the labels ``ar_test_classes`` adds: one ``data`` property per data set a test names, and
    ``xfail`` for a test marked so (an XPASS reads as a pass in JUnit). The reason is ``""`` unless
    the test was skipped (an XFAIL is a skip there). Ids as in :func:`_parse_junit_outcomes`."""
    try:
        root = ET.parse(str(junit_path)).getroot()
    except (OSError, ET.ParseError):
        return {}
    out: dict[str, tuple[list[str], str, bool]] = {}
    for case in root.iter("testcase"):
        props = [(p.get("name"), p.get("value", "")) for p in case.iter("property")]
        skipped = next((c for c in case if c.tag == "skipped"), None)
        reason = "" if skipped is None else (skipped.get("message") or (skipped.text or "").strip() or "skipped")
        out[f"{case.get('classname', '')}::{case.get('name', '')}"] = (
            sorted({v for n, v in props if n == _DATA_PROPERTY}), reason, any(n == _XFAIL_PROPERTY for n, _ in props))
    return out


def _junit_data_tests(junit_path: Path) -> dict[str, tuple[list[str], str]]:
    """``{test_id: (data sets, skip reason)}`` for the tests of the ``data`` class (:func:`_junit_classes`)."""
    return {t: (names, reason) for t, (names, reason, _x) in _junit_classes(junit_path).items() if names}


def _collected(out: str) -> list[str]:
    """The test ids a ``pytest -q --collect-only`` run printed (``<file>.py::<name>`` lines), once each."""
    return list(dict.fromkeys(m.group(0) for line in out.splitlines()
                              if (m := re.fullmatch(r"\S+\.py::\S.*", line.strip()))))


def _unverified(junit_path: Path) -> list[str]:
    """One line per test of the change that ran without being verified: skipped (a data test's skip is
    :func:`_data_skips`'), or marked xfail, whatever its outcome."""
    return [f"{t} was skipped: {reason}" if reason else f"{t} is marked xfail"
            for t, (names, reason, xfail) in sorted(_junit_classes(junit_path).items())
            if (reason and not names) or (xfail and not reason)]


def _data_skips(tests: dict[str, tuple[list[str], str]]) -> list[str]:
    """One line per skipped data test: its id, the data sets it needs and why it was skipped."""
    return [f"{test_id} (data {', '.join(names)}) was skipped: {reason}"
            for test_id, (names, reason) in sorted(tests.items()) if reason]


def _data_skip_detail(lines: list[str], target: ToolkitContract | None = None) -> str:
    """What a coder reads when a data test was skipped in the gate (``target``: the pipeline's toolkit)."""
    try:
        provided = ", ".join(sorted(_gate_data(target))) or "none"
    except ValueError:  # several toolkits and none named (run by hand)
        provided = "none"
    return ("A data test runs in the CI pipeline on the data set it names, and the pipeline runs every one: "
            + "; ".join(lines) + f". Data sets this pipeline provides: {provided}. Name one of them in "
            f"data(\"<name>\"); the test {_DATA_HOWTO}. Or give the test a synthetic input under tmp_path; "
            "when the change needs another data set, message the lead.")


#: The pytest plugin the gate loads into every test run: it labels each test of the toolkit's ``data``
#: class in the JUnit report with one ``data`` property per data set it names, so the gate counts
#: those skipped from the report itself. Markers come from the contract (``test_classes.data``).
_DATA_PROPERTY = "data"
_XFAIL_PROPERTY = "xfail"
_CLASSES_PLUGIN = "ar_test_classes"
_CLASSES_SOURCE = '''\
import os


def pytest_collection_modifyitems(config, items):
    marker = os.environ["AR_DATA_MARKER"]
    for item in items:
        for mark in item.iter_markers(marker):
            item.user_properties.append((%r, str(mark.args[0]) if mark.args else ""))
        if _expects_failure(item):
            item.user_properties.append((%r, "1"))


def _expects_failure(item):
    """Whether an xfail mark applies to the test: pytest's own evaluation of its conditions (a
    conditional ``xfail(False, ...)`` does not)."""
    if item.get_closest_marker("xfail") is None:
        return False
    try:
        from _pytest.skipping import evaluate_xfail_marks
    except ImportError:  # an older pytest: a mark whose literal condition is False does not apply
        return any(not (mark.args and mark.args[0] is False) and mark.kwargs.get("condition", True) is not False
                   for mark in item.iter_markers("xfail"))
    return evaluate_xfail_marks(item) is not None
''' % (_DATA_PROPERTY, _XFAIL_PROPERTY)


def _layer_b_verdict(rc1: int, outcomes: dict[str, str], out1: str) -> tuple[bool, str]:
    """Decide Layer B pass/fail from the first run's exit code + per-test outcome map.

    Pass ⇔ pytest exited 0 **and ≥1 test PASSED**. ``rc == 0`` alone is insufficient:
    pytest also exits 0 when every test is SKIPPED, so a suite whose data-guards
    (``skipif(not path.exists(...))``) all fire — the normal-path case when the validation
    data is absent or a path is hardcoded/off-host — would merge a tool that never ran,
    breaking §9.4 ("an untested tool is not mergeable"). Nothing verified ⇒ fail loud
    (→ rework or honest failure), never a silent pass.
    """
    if rc1 != 0:
        return False, _bounded_pytest_output(out1)
    if not any(outcome == "PASSED" for outcome in outcomes.values()):
        return False, (
            f"The change's test suite exited 0 but no test PASSED "
            f"({len(outcomes)} collected, all skipped/none executed) — the tool was not "
            f"verified. Give the tool a test that runs here: on a synthetic input under "
            f"tmp_path, or, for real data, a test of the data class (data(\"<name>\"): it {_DATA_HOWTO}), "
            f"which runs on a data set the CI pipeline provides.\n"
            + out1[-1500:]
        )
    return True, ""


async def _default_test_runner(worktree: Path, test_paths: list[str], *, runner: Any | None = None,
                               **kwargs: Any) -> dict:
    """:func:`_default_test_run` in a thread, so the run's event loop (every other unit, the UI socket,
    the human's ``/stop``) keeps turning while the tests run, as the coder's ``run_ci`` runs do.
    ``runner``: the ``env_build.StoppableRunner`` its pytest runs start through, a fresh one when none
    is given. A cancel of the awaiting coroutine (the stop's cancel of the run task) stops it, which
    kills the pytest under way and lets a queued one start nothing; the cancel propagates once the
    thread has returned, so no test run outlives the gate."""
    from auto_research.sandbox.env_build import StoppableRunner

    runner = runner if runner is not None else StoppableRunner()
    run = asyncio.ensure_future(asyncio.to_thread(_default_test_run, worktree, test_paths, runner=runner,
                                                  **kwargs))
    try:
        return await asyncio.shield(run)
    except asyncio.CancelledError:
        runner.stop()
        while not run.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({run})
        if not run.cancelled():
            run.exception()  # retrieved: the thread's own end (the stop's "stopped while it ran") is not news
        raise


def _default_test_run(
    worktree: Path, test_paths: list[str], *, timeout_s: int = 900,
    returns_tools: dict[str, tuple[str, str]] | None = None, masked: Path | None = None,
    environment: Any, regression: list[str] | tuple[str, ...] = (), validation: list | tuple = (),
    runner: Any | None = None, target: ToolkitContract, declared: tuple[CiJob, ...] = (),
    on_base: bool = False, cache: Path | None = None,
) -> dict:
    """Run the worktree's tests twice and compare **per-test outcomes** for determinism.

    Runs in an environment of the toolkit, started by the shared launcher as the REPL is, so the
    package's stack and externals are there; PYTHONPATH points at the worktree so the
    freshly-authored package imports.

    Each run writes a JUnit XML report (``--junitxml``) parsed into a ``{test_id: outcome}``
    map; the run is deterministic ⇔ the two maps are identical. This ignores log/timing/
    stdout volatility (chatty science tooling — growing INFO filelists, version banners) that
    a byte-compare false-flagged, and catches what matters: a test *outcome* that flips
    run-to-run (CLAUDE.md §9.4). ``timeout_s`` bounds **each** pytest invocation (resolved
    per-package by :func:`_gate_test_timeout`).

    Layer B passes only when pytest exits 0 **and** ≥1 test PASSED: an all-SKIPPED suite
    (validation data absent / hardcoded / off-host) also exits 0, and merging it would land a
    tool that never ran (§9.4). Nothing verified ⇒ fail, not silent pass.

    ``environment`` (B3c-2): the environment the tested package names (the toolkit's
    ``default_env`` for a package naming none), built from the judged definition by
    :func:`_gate_environment`. Its Python runs the tests, its activation sourced inside the jail
    (:func:`envs.in_environment`, never in this process: it is coder-written and not yet reviewed),
    its prefix and activation copy bound read-only.

    ``on_base``: the tree is the toolkit's launch commit, run for the launch check
    :func:`check_toolkit_ci_base` (no change, no ``test_paths``): the declared jobs' failures are worded
    for the person who keeps the toolkit.

    ``cache``: the gate run's one copy folder (:func:`_gate_run_cache`; main's ruling M1), shared by every
    environment group, into which each run fetches the data sets its own files name before its pytest
    starts; without one (a call by hand) the runner keeps its own for its runs.
    """
    import os

    from auto_research.sandbox.runner import private_folders

    cfg = _orchestration_config()
    from auto_research.env import private_variables

    python_exec = str(environment.python)
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp")}
    extra_ro = tuple(str(p) for p in (environment.prefix,
                                      *((environment.activate.parent,) if environment.activate else ())))

    from auto_research.store import ci
    from auto_research.toolkit_contract import data_needs, store_needs

    classes = target.test_classes
    # The data sets the launch pinned for the toolkit, seeded into a run's store on a test's request.
    data = _gate_data(target)
    # A store tool in the tree under test (`writes`, or a `record` argument), a test naming a data set
    # (main's ruling Q6), or a declared job's test taking the store fixture (R8-8): each run of its
    # package (a declared job's: the first part of its test path) gets a throwaway store of its own,
    # mirroring the configured one (`store.ci`); the real one stays out.
    tools = ci.store_tools(worktree, target)
    store_packages = (tools.packages
                      | {f.split("/", 1)[0] for files in data_needs(target, root=worktree)[0].values() for f in files}
                      | {f.split("/", 1)[0] for f in store_needs(target, root=worktree)})
    mirror = ci.mirror_of(cfg) if store_packages else None
    # The brief's validation records are copied in from the real store before each run that has a
    # store (S9): a record the real store lacks fails `layer_b.validation_data` before any test runs.
    validation = ([v.model_dump() if hasattr(v, "model_dump") else dict(v) for v in validation]
                  if tools.packages else [])
    outside: list[str] = []  # ruling E: versions no call wrote, from the sweep after each run
    if validation:
        missing, unreachable = ci.validation_problems(mirror, validation)
        if missing or unreachable:
            stopped = [CheckResult(
                name="layer_b.validation_data", layer="B", passed=False,
                detail=("The brief's validation data could not be copied into the CI pipeline's store: "
                        + "; ".join(missing) + ". The lead names records the toolkit's catalog tool "
                        "(data_catalog) lists; message "
                        "the lead with this check."))] if missing else []
            if unreachable:
                stopped.append(CheckResult(name=INFRA_REAL_STORE, layer="B", passed=False, detail=(
                    "The real store did not answer the CI pipeline's check of the brief's validation data: "
                    + "; ".join(unreachable) + ". The change was not judged; this lies outside it.")))
            return {"results": stopped, "findings": [], "deterministic": True, "determinism_detail": ""}

    def _run(junit_path: str, paths: list[str] | None = None, *, packages: frozenset[str] = frozenset(),
             sweep: bool = True, files: list[str] | tuple[str, ...] = (), marks: str | None = None,
             skip: list[str] | tuple[str, ...] = ()) -> tuple[int, str, dict[str, str], list[dict] | None]:
        """One pytest run: ``(exit code, output, outcomes, what its store recorded of each call)``,
        the last ``None`` for a run without a store. ``packages``: the packages whose tests it holds;
        it gets a store only when one of them declares a store tool (ruling C), names a data set (Q6) or
        is a declared job's taking the store fixture (R8-8). ``sweep``: whether the store is swept after
        it (ruling E); a declared job's run is not (main's ruling A on R8-8: the toolkit's own frozen
        checks, whose store helper's tests write through produce by design). ``files``, ``marks`` and
        ``skip``: what the run executes (its test paths, its ``-m`` selection, the paths it leaves out),
        read for the data sets it names (``data_needs(paths=, marks=)``), whose pinned products are
        fetched into the gate run's cache before its pytest starts, outside its timeout (main's ruling
        M1, the re-review's H1: only the sets this run's own files name)."""
        with contextlib.ExitStack() as stack:
            ci_store = None
            if mirror is not None and packages & store_packages:
                _prefetch(files, marks, skip)
                try:
                    ci_store = stack.enter_context(ci.throwaway(mirror, data_sets=data, writes=tools.writes,
                                                                validation=validation, cache=cache,
                                                                tools=tools.entries))
                except ci.ValidationRefused as exc:  # the brief's to fix: no test runs on it
                    raise _Stopped(CheckResult(name="layer_b.validation_data", layer="B", passed=False, detail=(
                        f"The brief's validation data could not be copied into the CI pipeline's store: {exc}. "
                        "Message the lead with this check."))) from None
                except ci.CopyFailed as exc:  # our own copy (a full disk while caching): outside the change
                    raise _Stopped(_copy_failed(str(exc), "the brief's validation data")) from None
                except Exception as exc:  # noqa: BLE001 — a fault outside the change (ruling B)
                    raise _Stopped(CheckResult(name=INFRA_STORE_START, layer="B", passed=False, detail=(
                        f"the throwaway store did not start ({type(exc).__name__}: {str(exc)[-600:]}). The "
                        "change was not judged; this lies outside it."))) from None
            rc, out, outcomes = _pytest(junit_path, paths, ci_store)
            if ci_store is not None and ci_store.infrastructure:  # the pins are the run's, never the change's
                raise _Stopped(CheckResult(name=INFRA_REAL_STORE, layer="B", passed=False, detail=(
                    "The run's store could not serve a data set the CI pipeline seeds: "
                    + "; ".join(ci_store.infrastructure) + ". The change was not judged; this lies outside it.")))
            if ci_store is not None and ci_store.copy_failures:  # our own copy, never the change's
                raise _Stopped(_copy_failed("; ".join(ci_store.copy_failures), "a data set a test seeds"))
            if ci_store is not None:
                unanswered = next((c for c in ci_store.calls if c.get("unreachable")), None)
                if unanswered is not None:  # a fault outside the change: the run is not judged (row G1)
                    raise _Stopped(CheckResult(name=INFRA_STORE_UNANSWERED, layer="B", passed=False, detail=(
                        f"the throwaway store did not answer a watched call ({unanswered.get('error', '')}). "
                        "The change was not judged; this lies outside it.")))
                try:
                    if sweep:
                        outside.extend(f"{v['bucket']}/{v['key']} version {v['version_id']}"
                                       for v in ci_store.sweep())
                except Exception as exc:  # noqa: BLE001 — the sweep could not list the store
                    raise _Stopped(CheckResult(name=INFRA_STORE_START, layer="B", passed=False, detail=(
                        f"the throwaway store could not be listed after the run ({type(exc).__name__}: {exc}). "
                        "The change was not judged; this lies outside it."))) from None
            return rc, out, outcomes, list(ci_store.calls) if ci_store is not None else None

    def _prefetch(files, marks: str | None, skip) -> None:
        """The pinned products of the data sets ``files`` name on the tests ``marks`` selects (``skip``
        left out), kept in the gate run's cache (``store.ci.prefetch``, bounded by ``timeout_s``, ended by
        the runner's stop); a fetch that failed stops the run before its pytest starts."""
        named = data_needs(target, root=worktree, paths=list(files), marks=marks)[0]
        pins = {name: data[name] for name, where in named.items()
                if name in data and any(f not in skip for f in where)}
        if not pins or cache is None:
            return
        try:
            ci.prefetch(mirror, pins, cache, timeout_s=timeout_s,
                        stopped=lambda: bool(getattr(runner, "stopped", False)))
        except ci.PrefetchFailed as exc:
            raise _Stopped(CheckResult(name=INFRA_REAL_STORE, layer="B", passed=False, detail=(
                f"The run's store could not serve a data set the tests name before they ran: {exc}. The change "
                "was not judged; this lies outside it."))) from None
        except ci.CopyFailed as exc:
            raise _Stopped(_copy_failed(str(exc), "a data set the tests name")) from None

    def _pytest(junit_path: str, paths: list[str] | None, ci_store) -> tuple[int, str, dict[str, str]]:
        # The return check's recorder (G15) loads in both runs, so the two argvs stay identical for
        # the determinism compare; each run records into its own directory beside its JUnit file.
        plugin_dir = Path(junit_path).with_suffix(".returns")
        store_env = ci_store.env if ci_store is not None else {}
        plugin_args, run_env = returns.install(plugin_dir, returns_tools or {}, {**env, **store_env})
        # The test-class labels (`data` tests in the JUnit report), and the store's relay into the
        # jail's own loopback (idle in a run without a store), from the same folder.
        (plugin_dir / f"{_CLASSES_PLUGIN}.py").write_text(_CLASSES_SOURCE, encoding="utf-8")
        (plugin_dir / f"{ci.PLUGIN_NAME}.py").write_text(ci.PLUGIN_SOURCE, encoding="utf-8")
        run_env["AR_DATA_MARKER"] = classes.data
        # Only the plugins named here load (``-p``): one installed in the environment and loaded by its
        # entry point (pytest-randomly reordering, a rerun plugin) would change what the gate judges.
        run_env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        # The change's own tests: every class but live (no network here); `paths` brings its own selection.
        argv = [python_exec, "-m", "pytest", "-p", "no:cacheprovider", *plugin_args, "-p", _CLASSES_PLUGIN,
                "-p", ci.PLUGIN_NAME, "-q", f"--junitxml={junit_path}",
                *(["-m", f"not ({classes.live})", *test_paths] if paths is None else paths)]
        # A clean start in the environment, inside the jail below (the shared launcher).
        import shlex

        from auto_research.sandbox.envs import in_environment

        script = in_environment(environment, f'{shlex.quote(python_exec)} "$@"', worktree, pass_args=True,
                                keep=("AR_RETURNS_OUT", "AR_RETURNS_TOOLS", "AR_RETURNS_COPY_CAP", "PYTHONPATH",
                                      "AR_DATA_MARKER", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", *store_env))
        argv = ["/bin/bash", "--noprofile", "--norc", "-c", script, "_", *argv[1:]]
        # The OS jail, with **no network** (§12): a mergeability verdict that can reach the network
        # is a verdict that depends on something other than the data on disk, and §9.4's premise is
        # real local input. Verified against all 30 existing Layer-B suites before being turned on.
        # A run with a store sees its socket folder, read-only, and nothing else of it.
        run_env = {**run_env, "PYTHONNOUSERSITE": "1"}
        # Its own folder for each declared private variable (F23), shared by both runs like the
        # private /tmp. In an environment, the launcher puts the kept part back after the activation
        # (an activation may point the variable at the real home's folder, F23).
        private = _gate_private_tmp(junit_path)
        run_env, _ = private_folders(run_env, private_variables(cfg), at="/tmp", create=private, alone=True)
        argv, run_env = _jailed_pytest(
            argv, env=run_env, junit_path=junit_path, worktree=worktree, masked=masked,
            extra_ro=(*extra_ro, *((str(ci_store.socket_dir),) if ci_store is not None else ())))
        # One pytest scratch folder for both runs, which pytest wipes when each run starts: run 1's
        # scratch is gone before run 2, whatever TMPDIR says.
        argv = [*argv, "--basetemp=/tmp/pytest-gate"]
        try:
            # ``runner``: a ``StoppableRunner`` whose stop kills the run (a cancel of the gate, the coder's
            # run_ci's stop); ``subprocess.run`` only for a call of this body by hand.
            proc = (runner or subprocess.run)(
                argv,
                cwd=str(worktree), capture_output=True, text=True, env=run_env, timeout=timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            # A test that runs longer than the cap is a Layer-B *failure* (rework, then honest
            # failure), never an exception that aborts the whole run. Keep any partial output.
            # (a ``StoppableRunner`` hands it over undecoded, as ``Popen.communicate`` raises it)
            partial_out = "".join(p.decode(errors="replace") if isinstance(p, bytes) else p
                                  for p in (exc.stdout, exc.stderr) if isinstance(p, (str, bytes)))
            return 124, f"pytest timed out after {exc.timeout:.0f}s\n{partial_out}".strip(), {}
        return (
            proc.returncode,
            (proc.stdout + proc.stderr).strip(),
            _parse_junit_outcomes(Path(junit_path)),
        )

    # JUnit reports go to a throwaway dir outside the worktree, so they never pollute the
    # changeset (collect_targets) or survive a later git clean.
    try:
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as cleanup:
            # The validation records' and data sets' bytes, kept once per gate run (`cache`) and copied
            # into each run's store; outside every jail (the JUnit folder is bound into it).
            if cache is None and (validation or data):
                cache = Path(tempfile.mkdtemp(prefix="ar-ci-copies-"))
                cleanup.callback(shutil.rmtree, cache, True)
            own = frozenset(path.split("/", 1)[0] for path in test_paths)
            change = {"packages": own, "files": test_paths, "marks": f"not ({classes.live})"}
            rc1, out1, map1, calls1 = _run(str(Path(td) / "junit1.xml"), **change) if test_paths else (0, "", {}, None)
            data1 = _junit_data_tests(Path(td) / "junit1.xml") if test_paths else {}
            unverified1 = _unverified(Path(td) / "junit1.xml") if test_paths else []
            # The change's live tests, collected only (nothing runs): the co-lead reviews each.
            live1 = _collected(_run(str(Path(td) / "junit_live.xml"),
                                    ["--collect-only", "-m", classes.live, *test_paths])[1]) if test_paths else []
            # Run 1's pytest scratch goes before run 2 (human ruling 2026-10-06): a toolkit suite can
            # leave tens of GB there (measured: 65 GB in 10 min), and two runs' worth filled the disk.
            for scratch in _gate_private_tmp(str(Path(td) / "junit1.xml")).glob("pytest-of-*"):
                shutil.rmtree(scratch, ignore_errors=True)
            _rc2, _out2, map2, _calls2 = (_run(str(Path(td) / "junit2.xml"), **change) if test_paths
                                          else (0, "", {}, None))
            return_checks, return_findings = (
                returns.judge(Path(td) / "junit1.returns", returns_tools, calls1)
                if returns_tools and test_paths else ([], [])
            )
            regression_checks: list[CheckResult] = []
            seen = {(c.name, c.detail) for c in return_checks}

            serial = itertools.count()

            def once(check: str, runs: list[tuple[str, list[str]]], marks: str, *, what: str, one: str,
                     ignored: list[str], closing: str, selects: bool = False, sweep: bool = True) -> None:
                """Each of ``runs`` (``(label, paths)``) once, its ``marks`` selected, outside the
                determinism maps, one pytest call per run (two packages' test files may share a name);
                one check ``check`` for all of them, and the recorder's judgement of the watched tools
                they happen to call. ``what`` names the tests, ``one`` a test of them, in a failure's detail.
                ``selects``: a run that selects no test (pytest exit 5), or whose every test skipped, fails
                the check (a declared job that passes no test verifies nothing, ruling C1); otherwise it
                passes (a package with no fast test)."""
                against = "on the toolkit's launch commit" if on_base else "with this change"
                failing: dict[str, str] = {}  # test id -> what it returned
                unfinished: list[tuple[str, str]] = []  # (what happened, pytest output)
                data_skipped: list[str] = []  # a data test the gate skipped fails the change too
                passed_any = False  # a declared job passes only when one of its tests passed (ruling C1)
                at = len(regression_checks)
                for label, paths in runs:
                    junit3 = Path(td) / f"junit_once{next(serial)}.xml"
                    # junit_logging=all: each failure's captured output travels with it in the report.
                    rc3, out3, map3, calls3 = _run(str(junit3), ["-m", marks, "-o", "junit_logging=all", *ignored,
                                                                  *paths],
                                                   packages=frozenset(p.split("/", 1)[0] for p in paths),
                                                   sweep=sweep, files=paths, marks=marks,
                                                   skip=[i.removeprefix("--ignore=") for i in ignored])
                    texts = _junit_failures(junit3)
                    broken = [t for t, outcome in map3.items() if outcome not in ("PASSED", "SKIPPED")]
                    failing.update({t: texts.get(t, "") for t in broken})
                    passed_any = passed_any or any(outcome == "PASSED" for outcome in map3.values())
                    data_skipped.extend(_data_skips(_junit_data_tests(junit3)))
                    if rc3 == 2 and broken:
                        unfinished.append((f"pytest stopped at a collection error in {label}, so its other tests "
                                           "ran no further", ""))
                    elif rc3 == 5 and selects:
                        unfinished.append((f"the {what} in {label} selected no test (marks {marks!r}); the "
                                           f"toolkit's {CI_FILE} names what the job runs"
                                           + ("" if on_base else ", outside this change: message the lead with "
                                              "this check"), ""))
                    elif rc3 not in (0, 5) and not broken:  # 5: no selected test there
                        unfinished.append((f"the {what} in {label} did not finish within {timeout_s}s"
                                           if rc3 == 124 else
                                           f"the {what} in {label} ended with pytest exit code {rc3}", out3))
                    # The recorder loads when a test reaches its call; a run where none did has nothing to judge.
                    if returns_tools and any(outcome in ("PASSED", "FAILED") for outcome in map3.values()):
                        watched_checks, _unobserved = returns.judge(junit3.with_suffix(".returns"), returns_tools, calls3)
                        for c in watched_checks:
                            if not c.passed and (c.name, c.detail) not in seen:
                                seen.add((c.name, c.detail))
                                regression_checks.append(c)
                if selects and not passed_any and not unfinished and not failing:
                    # Every selected test skipped: the job verified nothing (ruling C1, as the change's
                    # own tests need one that passed).
                    unfinished.append((f"no test of the {what} passed (every selected test skipped, marks "
                                       f"{marks!r}); the toolkit's {CI_FILE} names what the job runs"
                                       + ("" if on_base else ", outside this change: message the lead with "
                                          "this check"), ""))
                names = sorted(failing)
                shown = names[:_REGRESSION_SHOWN]
                share = _layer_b_output_cap() // max(1, len(shown) + sum(1 for _what, out in unfinished if out))
                parts = [f"{one} that fails {against}: {t}\n{_bounded_text(failing[t], share)}"
                         for t in shown]
                rest = names[len(shown):]
                if rest:
                    parts.append(f"and {len(rest)} more {what} that fail {against}: "
                                 + ", ".join(rest[:20]) + (f" and {len(rest) - 20} more" if len(rest) > 20 else ""))
                parts += [line + (":\n" + _bounded_text(out, share) if out else ".") for line, out in unfinished]
                if data_skipped:
                    parts.append(_data_skip_detail(data_skipped, target))
                ok = not (failing or unfinished or data_skipped)
                regression_checks.insert(at, CheckResult(
                    name=check, layer="B", passed=ok, detail="" if ok else "\n\n".join(parts + [closing])))

            if regression:
                # Each package's earlier fast tests, once, for regression (user rules 2026-11-04).
                once("layer_b.regression", [(folder, [folder]) for folder in regression], classes.fast,
                     what="earlier tests", one="an earlier test", ignored=[f"--ignore={path}" for path in test_paths],
                     closing="Make the change keep every earlier fast test of the toolkit passing.")
            for job in declared:
                # The toolkit's own CI jobs (its ci.yaml, bound at the launch; step 6 K3), each once,
                # its marks selected, over test paths outside every package (preflight toolkit_ci).
                once(job.report_name, [(", ".join(job.tests), list(job.tests))], job.marks,
                     what=f"tests of the toolkit's CI job {job.name}",
                     one=f"a test of the toolkit's CI job {job.name}", ignored=[], selects=True, sweep=False,
                     closing=(f"Make the job pass on the toolkit's branch (its tests or its {CI_FILE}), commit, "
                              "and launch again." if on_base else
                              f"Make the change keep the toolkit's CI job {job.name} passing (its {CI_FILE})."))
    except _Stopped as stop:
        # A run that cannot be judged (its store, the brief's data) ends Layer B with that one
        # check: no partial verdict beside it (ruling B: an infrastructure fault is the only failure).
        return {"results": [stop.check], "findings": [], "deterministic": True, "determinism_detail": ""}

    results: list[CheckResult] = []
    if validation:
        results.append(CheckResult(name="layer_b.validation_data", layer="B", passed=True,
                                   detail=f"{len(validation)} validation records copied into each run's store "
                                          f"({ci.ENV_VALIDATION})"))
    if test_paths:
        passed, detail = _layer_b_verdict(rc1, map1, out1)
        results.append(CheckResult(name="layer_b.pytest", layer="B", passed=passed, detail=detail))
        if data1:
            # A data test the gate skipped fails the change (counted from run 1's JUnit report).
            skipped = _data_skips(data1)
            results.append(CheckResult(
                name="layer_b.data", layer="B", passed=not skipped,
                detail=_data_skip_detail(skipped, target) if skipped else f"{len(data1)} data tests ran"))
        # Every other test of the change runs and passes here: a skip or an xfail verifies nothing.
        results.append(CheckResult(
            name="layer_b.skipped", layer="B", passed=not unverified1,
            detail="" if not unverified1 else (
                "Every test of the change runs and passes in the CI pipeline: " + "; ".join(unverified1)
                + ". Make each one run here, on a synthetic input under tmp_path or as a data(\"<name>\") "
                "test on a data set the pipeline provides, and assert what it checks without xfail. A live "
                "test is one that reaches the network: the pipeline lists it for review and runs it only "
                "where there is network.")))
        if live1:
            # The change's own live tests are deselected here (no network): listed for the co-lead.
            results.append(CheckResult(
                name="layer_b.live", layer="B", passed=True,
                detail=f"{len(live1)} tests of the change are marked live (they reach the network) and "
                       "did not run here; the co-lead reviews each: " + ", ".join(live1)))
    results.extend(return_checks)
    results.extend(regression_checks)
    if outside:
        shown = list(dict.fromkeys(outside))
        results.append(CheckResult(name="layer_b.returns.store", layer="B", passed=False, detail=(
            f"The test runs left {len(shown)} version(s) in the store that no tool call wrote (written outside a "
            "call): " + ", ".join(shown[:10]) + (" …" if len(shown) > 10 else "") + ". Write the store through "
            "the toolkit's tools, within their calls (a tool's thread or process ends before it returns), and "
            "stage a test's inputs through the seed fixture (TOOLKIT_STORE_SEED: a data set, or synthetic bytes "
            "as a product) or the brief's validation data.")))
    deterministic, detail = _outcomes_determinism(map1, map2)
    return {
        "results": results,
        "findings": return_findings,
        "deterministic": deterministic,
        "determinism_detail": detail,
    }


def _gate_private_tmp(junit_path: str) -> Path:
    """The Layer-B run's private ``/tmp``: inside the JUnit ``TemporaryDirectory``, removed with it.

    Both determinism runs share it (they share the JUnit directory), which is what lets a test that
    leaves state behind in ``/tmp`` show up as an outcome flip rather than be hidden by a fresh one.
    """
    path = Path(junit_path).parent / "tmp"
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def _jailed_pytest(
    argv: list[str], *, env: dict[str, str], junit_path: str, worktree: Path | None = None,
    masked: Path | None = None, extra_ro: tuple[str, ...] = (),
) -> tuple[list[str], dict[str, str]]:
    """The Layer-B pytest invocation in the OS jail, network denied, and ``env`` as its whole
    environment (``jail.command``). ``extra_ro``: the environment's prefix and activation, and a
    run's throwaway store's socket folder.

    The JUnit report is written to a throwaway directory outside the worktree, so that directory
    has to be writable inside the jail too — otherwise the run succeeds and its outcome map comes
    back empty, which the determinism compare would read as "no tests ran". The worktree under test
    is bound writable explicitly: a benchmark trial's tree lives under the host ``/tmp``, which the
    private ``/tmp`` below no longer exposes.
    """
    from auto_research.sandbox import jail
    from auto_research.sandbox.jail import JAIL_HOME_AT, JailPolicy

    software, _ = jail.configured_roots()
    # Its own home, inside the JUnit temporary folder and removed with it: a shared one let a
    # coder-written test leave a `.pth` or an `Xspec.init` for every later gate (F22 review).
    home = Path(junit_path).parent / "home"
    home.mkdir(parents=True, exist_ok=True)
    host_tmp = Path("/tmp").resolve()
    tree = Path(worktree).resolve() if worktree else None
    # Writable: the worktree under test, the JUnit folder and its own home -- nothing else. This
    # process runs coder-authored code nobody has reviewed yet (F24, 2026-10-06), and the host /tmp
    # is replaced by a private one (F20 review): it holds other sessions' trees and credential
    # files. The JUnit folder, usually under the host /tmp, is still bound on top of the private one.
    # Hermetic (step 0b): of the allow-list only the read-only roots (the software the environments
    # use: a human base, the externals), never a writable one (the runs' folders, the toolkit
    # checkout); data reaches the tests only through the run's throwaway store (its data sets seeded there).
    others = tuple(
        e for e in software
        if Path(e).resolve() != host_tmp and (tree is None or Path(e).resolve() != tree)
    )
    policy = JailPolicy(
        ro=(*others, *extra_ro),
        rw=(str(Path(junit_path).parent), *((str(worktree),) if worktree else ()), str(home)),
        network=False,
        home=str(home),
        label="gate",
        tmp=str(_gate_private_tmp(junit_path)),
        home_at=JAIL_HOME_AT,
        # The real worktree, when the tests run on an export of it: hidden, so a test cannot
        # import an unjudged file from it by absolute path (B3c-1 review 5).
        masked=(str(masked),) if masked is not None else (),
    )
    return jail.command(policy, argv, env=env)


def _junit_failures(junit_path: Path) -> dict[str, str]:
    """``{test_id: what it returned}`` for each failed or erroring test of a ``--junitxml`` report:
    the ``<failure>``/``<error>`` element's message and pytest's report text, then the test's
    captured output when the report carries it (``junit_logging``); a test reported twice (a
    failure, then a teardown error) keeps both. Ids as in :func:`_parse_junit_outcomes`. ``{}``
    when the report is absent or unparseable."""
    try:
        root = ET.parse(str(junit_path)).getroot()
    except (OSError, ET.ParseError):
        return {}
    texts: dict[str, str] = {}
    for case in root.iter("testcase"):
        failed = [c for c in case if c.tag in ("failure", "error")]
        if not failed:
            continue
        body = (failed[0].text or "").strip()
        message = failed[0].get("message", "")
        parts = [body if message and message in body else "\n".join(filter(None, (message, body)))]
        parts += [f"[captured {c.tag}]\n{c.text.strip()}" for c in case
                  if c.tag in ("system-out", "system-err") and (c.text or "").strip()]
        test_id = f"{case.get('classname', '')}::{case.get('name', '')}"
        texts[test_id] = "\n\n".join(filter(None, (texts.get(test_id), *parts)))
    return texts


def _parse_junit_outcomes(junit_path: Path) -> dict[str, str]:
    """Parse a pytest ``--junitxml`` report into ``{test_id: outcome}``.

    ``test_id`` is ``"<classname>::<name>"``; ``outcome`` ∈ ``{PASSED, FAILED, ERROR,
    SKIPPED}`` read from each ``<testcase>``'s child element (``<error>``→ERROR,
    ``<failure>``→FAILED, ``<skipped>``→SKIPPED, none→PASSED). Only the per-test verdict is
    read — timing/log/stdout volatility is ignored. Returns ``{}`` if the report is absent or
    unparseable (e.g. a collection crash), in which case Layer B's ``rc != 0`` fails the gate
    on its own.
    """
    try:
        root = ET.parse(str(junit_path)).getroot()
    except (OSError, ET.ParseError):
        return {}
    outcomes: dict[str, str] = {}
    for case in root.iter("testcase"):
        test_id = f"{case.get('classname', '')}::{case.get('name', '')}"
        outcome = "PASSED"
        for child in case:
            if child.tag == "error":
                outcome = "ERROR"
                break
            if child.tag == "failure":
                outcome = "FAILED"
                break
            if child.tag == "skipped":
                outcome = "SKIPPED"
                break
        outcomes[test_id] = outcome
    return outcomes


def _outcomes_determinism(map1: dict[str, str], map2: dict[str, str]) -> tuple[bool, str]:
    """Determinism ⇔ the two per-test outcome maps are identical (keys **and** values).

    Catches an outcome that flips run-to-run and the same-count/different-tests swap a bare
    return-code compare would miss; ignores log/stdout volatility (never in the maps).
    Returns ``(deterministic, detail)`` — ``detail`` names every diverging test.
    """
    if map1 == map2:
        return True, ""
    ids = sorted(set(map1) | set(map2))
    diffs = [
        f"{tid}: {map1.get(tid, '<absent>')} → {map2.get(tid, '<absent>')}"
        for tid in ids
        if map1.get(tid) != map2.get(tid)
    ]
    return False, "test outcomes differ between two runs: " + "; ".join(diffs)


def _gate_test_timeout(worktree: Path, targets: dict[Path, set[int] | None],
                       target: ToolkitContract | None = None) -> int:
    """Resolve the per-pytest-invocation timeout (seconds) for the gate's Layer-B run.

    Value: ``max`` of ``orchestration.yaml: gate_test_timeout_s`` (default 900) and every
    ``tool_config.yaml: gate_test_timeout_s`` declared by a package the changeset actually
    touched. No upper clamp — this is trusted human/coder infra (mirrors ``call_timeout_s``,
    sandbox/DOCS.md); a slow tool (e.g. a real archive download, run twice by a
    reproducibility test) sets its own ceiling beside its ``call_timeout_s``. Reading the
    touched packages (not the brief's advisory ``target_domain``, [A12]) means one pytest run
    over a whole authored chain honours the slowest package's declared ceiling. ``target``: the
    toolkit whose packages count (:func:`_target`; read only when ``targets`` holds a file).
    """
    best = int(_orchestration_config().get("gate_test_timeout_s") or 900)
    for pkg_root in (_touched_packages(worktree, targets, _target(target)).values() if targets else ()):
        pkg_cfg = pkg_root / "tool_config.yaml"
        try:
            with pkg_cfg.open("r", encoding="utf-8") as f:
                data = load_yaml(f) or {}
            val = data.get("gate_test_timeout_s")
            if val is not None:
                best = max(best, int(val))
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            pass
    return best


def _orchestration_config() -> dict:
    """Load and cache the configured ``orchestration.yaml`` (best-effort).

    Cached **on the resolved path** rather than on nothing: an override is a per-process decision
    set before the process starts, so in a real run the key never changes, but keying on it means a
    test that points the process elsewhere is not served the previous directory's answer.
    """
    return _load_yaml(orchestration_yaml())


# ----------------------------------------------------------------------------
# The gate
# ----------------------------------------------------------------------------


#: The pipeline's jobs, in the order the report lists them (``schemas.merge.GATE_JOBS``): every one
#: required; this module holds the checks of each (``_job_of``).
JOBS = GATE_JOBS

class _Stopped(Exception):
    """A Layer-B run that cannot judge the change: ``check`` says why (an infrastructure fault, or the
    brief's validation data)."""

    def __init__(self, check: CheckResult) -> None:
        super().__init__(check.detail)
        self.check = check


#: Faults outside the change (ruling B): the run's throwaway store did not start or could not be
#: listed (passing: worth a retry), the real store did not answer (likely to recur until a human acts).
INFRA_STORE_START, INFRA_REAL_STORE = "infrastructure.store_start", "infrastructure.real_store"
#: The run's throwaway store did not answer a watched call's opening read (passing; row G1).
INFRA_STORE_UNANSWERED = "infrastructure.store_unanswered"
#: The CI pipeline could not keep its own copy of the run's bytes (an ``OSError`` of ours, a full disk
#: while caching; likely to recur until a human acts; main's follow-up to review L1).
INFRA_CI_COPY = "infrastructure.ci_copy"
#: The faults outside the change likely to recur until a human acts (``GateReport.infrastructure``).
_INFRA_RECURRING = frozenset({INFRA_REAL_STORE, INFRA_CI_COPY})


def _copy_failed(lines: str, what: str) -> CheckResult:
    """The check a copy of ours that failed stops a run with (:data:`INFRA_CI_COPY`), naming ``what``."""
    return CheckResult(name=INFRA_CI_COPY, layer="B", passed=False, detail=(
        f"The CI pipeline could not copy {what} for the tests: {lines}. The change was not judged; this lies "
        "outside it."))


@contextlib.contextmanager
def _gate_run_cache():
    """One copy folder for a whole gate run (main's ruling M1), shared by every environment group
    (:func:`_default_test_runner`'s ``cache``) and removed after it: each run fetches into it, before its
    pytest starts, the pinned products of the data sets its own files name (the re-review's H1), and an
    object kept there is never fetched again."""
    cache = Path(tempfile.mkdtemp(prefix="ar-ci-copies-"))
    try:
        yield cache
    finally:
        shutil.rmtree(cache, ignore_errors=True)

#: The checks whose name alone does not say their job (the rest go by prefix, ``_job_of``).
_JOB_OF_CHECK = {
    "structural.changes_allowed": "change_scope",
    "structural.tests_left_tree_unchanged": "change_scope",
    "structural.env_resolves": "environments",
    "structural.argument_kinds": "minting",
    "structural.return_roles": "minting",
    "layer_b.regression": "regression",
}


def _job_of(name: str) -> str:
    """The job a check belongs to. A declared job's check carries the job's name (``toolkit.<name>``);
    a check of the test run no rule names is the tests job's."""
    if name in _JOB_OF_CHECK:
        return _JOB_OF_CHECK[name]
    if name.startswith(CI_JOB_PREFIX):
        return name
    for prefix, job in (("structural.env_definition.", "environments"), ("layer_b.env.", "environments"),
                        ("no_fabrication.", "no_fabrication"), ("provenance.", "minting"),
                        ("layer_b.returns", "minting"), ("structural.", "structural")):
        if name.startswith(prefix):
            return job
    return "tests"


def _pipeline(layer_a: list[CheckResult], layer_b: list[CheckResult], skipped: dict[str, str],
              declared: tuple[str, ...] = ()) -> list[GateJob]:
    """Every job of :data:`JOBS`, then each of the toolkit's ``declared`` jobs (``toolkit.<name>``),
    with its status. A failed check fails its job, whatever else holds;
    otherwise a job the gate did not run is ``skip`` with the reason in ``skipped``; the tests job
    fails when no test of the change ran (an untested tool is not mergeable, §9.4); a job with no
    check fails, except ``environments`` and ``regression``, which may have nothing to run and skip
    saying so; else ``pass``."""
    order = required_jobs(declared)
    checks: dict[str, list[CheckResult]] = {job: [] for job in order}
    for check in (*layer_a, *layer_b):
        checks.setdefault(_job_of(check.name), []).append(check)
    jobs = []
    for job in order:
        mine = checks[job]
        names = [c.name for c in mine]
        failed = [c.name for c in mine if not c.passed]
        if failed:
            jobs.append(GateJob(name=job, status="fail", reason="failed: " + ", ".join(failed), checks=names))
        elif job in skipped:
            jobs.append(GateJob(name=job, status="skip", reason=skipped[job], checks=names))
        elif job == "tests" and not any(c.layer == "B" for c in mine):
            jobs.append(GateJob(name=job, status="fail", checks=names,
                                reason="no test of the change ran (an untested tool is not mergeable)"))
        elif not mine and job in _NOTHING_TO_CHECK:
            jobs.append(GateJob(name=job, status="skip", reason=_NOTHING_TO_CHECK[job]))
        elif not mine:
            jobs.append(GateJob(name=job, status="fail", reason="it ran no check"))
        else:
            jobs.append(GateJob(name=job, status="pass", checks=names))
    return jobs


#: The jobs that may have nothing to run, and the reason each then gives.
_NOTHING_TO_CHECK = {
    "environments": "the change touches no environment definition and its packages name none",
    "regression": "the toolkit holds no earlier tests",
}


def _passed(jobs: list[GateJob], declared: tuple[str, ...] = ()) -> bool:
    """The verdict, from the required jobs only (``schemas.merge.jobs_pass``): every job listed (ours
    and the toolkit's ``declared`` ones), none failed, and the change's own tests passed."""
    return jobs_pass(jobs, declared)


def _report_hash(layer_a: list[CheckResult], layer_b: list[CheckResult]) -> str:
    payload = json.dumps(
        [[c.name, c.passed, c.detail] for c in (*layer_a, *layer_b)], sort_keys=True
    )
    return hashlib.sha256(payload.encode()).hexdigest()


@contextlib.asynccontextmanager
async def _stops_with(runner: Any | None, what: str):
    """The block a ``runner`` (an ``env_build.StoppableRunner``) stops: its stop kills the pytest runs
    it starts, and a watch cancels the block, so an environment build ends through
    :func:`_gate_environment`'s own cancel handler; the block then raises :class:`CiStopped` (``what``
    names it). Without a runner, the block as it is."""
    if runner is None:
        yield
        return
    task = asyncio.current_task()
    entry = task.cancelling()
    sent: list[bool] = []

    async def watch() -> None:
        while not runner.stopped:
            await asyncio.sleep(0.2)
        sent.append(True)
        task.cancel()

    watcher = asyncio.ensure_future(watch())
    try:
        yield
    except asyncio.CancelledError:
        if sent:
            task.uncancel()  # the watch's own cancel ends here
        if not runner.stopped or task.cancelling() > entry:
            raise  # a cancel from outside (the run's stop) goes on as itself
        raise CiStopped(f"{what} was stopped") from None
    except Exception:
        if runner.stopped:
            raise CiStopped(f"{what} was stopped") from None
        raise
    finally:
        watcher.cancel()


async def run_gate(
    worktree: Path,
    tool_spec: ToolSpec,
    *,
    target: ToolkitContract | None = None,
    test_runner: TestRunner | None = None,
    config: dict | None = None,
    runner: Any | None = None,
) -> GateReport:
    """:func:`_run_gate`, stopped by ``runner`` (an ``env_build.StoppableRunner``; the authoring session's,
    which its halt stops): its stop kills the default runner's pytest runs and ends the gate with
    :class:`CiStopped` (:func:`_stops_with`), never a verdict."""
    async with _stops_with(runner, "the CI pipeline"):
        return await _run_gate(worktree, tool_spec, target=target, test_runner=test_runner, config=config,
                               runner=runner)


async def _run_gate(
    worktree: Path,
    tool_spec: ToolSpec,
    *,
    target: ToolkitContract | None = None,
    test_runner: TestRunner | None = None,
    config: dict | None = None,
    runner: Any | None = None,
) -> GateReport:
    """Run the deterministic gate — the toolkit's CI pipeline — over an authored tool in
    ``worktree`` (§9.4): the one entry point for every job of :data:`JOBS`.

    ``GateReport.passed`` ⇔ no required job fails ∧ the tests job passed (every check passes,
    the change's own tests ran, passed and gave the same outcomes twice). Determinism here means **the two runs yield the same per-test
    outcomes** (a junit ``{test_id: outcome}`` map compare), not byte-identical output.
    Tier-3 ``findings`` are recorded but never flip ``passed``. ``test_runner`` is injectable
    so the loop/structure is exercised without a live science stack; the default runs pytest
    twice with the analyst interpreter (timeout per :func:`_gate_test_timeout`).

    ``target``: the toolkit the change is to (its packages, manifest-key naming, default environment,
    test classes and store tools), the authoring session's (``AuthoringSession.target``, bound into
    the session's default gate); ``None`` only for a gate run by hand (:func:`_target`).
    """
    worktree = Path(worktree)
    cfg = config if config is not None else _code_gate_config()
    target = _target(target)
    # The toolkit's own CI jobs, as the launch bound them (never read from the tree under judgement).
    declared = tuple(job.name for job in declared_ci(target).jobs)

    targets = collect_targets(worktree, target)
    # Enumerated once, here, BEFORE Layer B runs: an artifact a tool's own test writes into the
    # worktree must not be able to fail `changes_allowed` in the same gate run (F2).
    all_changes = collect_all_changes(worktree)
    manifest = changeset_manifest(worktree, target)
    base = _git(worktree, "rev-parse", "HEAD").strip()

    watched = None
    if test_runner is None:
        test_runner, watched = _default_runner(worktree, targets, tool_spec, runner, target=target)

    layer_a: list[CheckResult] = []
    findings: list[CheckResult] = []

    # A.1 no-fabrication + A.2 provenance, per changed file.
    for path, added in targets.items():
        rel = str(path.relative_to(worktree))
        raw_bytes = path.read_bytes()
        # Binary / undecodable files in a toolkit diff are data, which never belongs in
        # the toolkit (§9.5). Hard-fail to the author (it flows through the L2 rework loop
        # like any other gate failure) — never an exception that breaks the pipeline.
        if b"\x00" in raw_bytes:
            layer_a.append(CheckResult(
                name="no_fabrication.binary", layer="A", passed=False,
                detail=f"{rel} — binary file in toolkit diff; data lives outside the toolkit (a data set, or a fixture the test builds under tmp_path)",
            ))
            continue
        try:
            source = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            layer_a.append(CheckResult(
                name="no_fabrication.binary", layer="A", passed=False,
                detail=f"{rel} — undecodable (non-UTF-8) file in toolkit diff; data lives outside the toolkit (a data set, or a fixture the test builds under tmp_path)",
            ))
            continue
        if rel.endswith(".py") and re.search(r"^[ \t\f]*#.*?coding[:=][ \t]*(?!utf-?8\b)[-\w.]+", "\n".join(source.split("\n")[:2]), re.I | re.M):
            # Python decodes a source by its PEP 263 cookie at import, the scans read UTF-8: under
            # `utf-7` a "comment" is code (B3c-1 review 31). UTF-8 only.
            layer_a.append(CheckResult(
                name="no_fabrication.encoding", layer="A", passed=False,
                detail=f"{rel} — a source-encoding declaration other than utf-8; write UTF-8 and drop it",
            ))
            continue
        if re.search(r"\r(?!\n)", source):
            # Python reads a lone CR as a line break, git does not: every scan scoped to git's
            # added lines would then look at the wrong ones (B3c-1 review 27). No source needs one.
            layer_a.append(CheckResult(
                name="no_fabrication.line_endings", layer="A", passed=False,
                detail=f"{rel} — a carriage return without a line feed; use \\n line endings",
            ))
            continue
        if _ENV_PINNED_RE.match(rel):
            # A pinned list of URLs and hashes, checked line by line in A.3: only its comment
            # lines are prose (a package named like a banned word, `mock`, is not).
            source = "\n".join(ln if ln.lstrip().startswith("#") else "" for ln in source.split("\n"))
        try:
            if rel.endswith(".py") and not _ENV_PINNED_RE.match(rel):
                hard, finds = scan_python_source(rel, source, added=added, config=cfg)
                layer_a.extend(hard)
                findings.extend(finds)
                if not _TEST_RE.search(rel):   # a test's figure dicts are fixtures, not tool returns
                    layer_a.extend(scan_figure_shape(rel, source, added=added))
            else:
                hard, finds = scan_text_source(rel, source, added=added, config=cfg)
                layer_a.extend(hard)
                findings.extend(finds)
        except (RecursionError, MemoryError):
            # A file nested too deeply to parse or walk is a failed check, never a crash that ends
            # the authoring (B3c-1 review 29).
            layer_a.append(CheckResult(
                name="no_fabrication.syntax", layer="A", passed=False,
                detail=f"{rel} — nested too deeply to scan; write it as plain, shallow code",
            ))

    # A.3 structural.
    structural = check_structural(worktree, tool_spec, targets, all_changes, target=target)
    layer_a.extend(structural)

    # Summarising no-fabrication/provenance as explicit PASS checks aids the feedback msg.
    if not any(c.name.startswith("no_fabrication") and not c.passed for c in layer_a):
        layer_a.append(CheckResult(name="no_fabrication.scan", layer="A", passed=True, detail="clean"))

    # Layer B + determinism — only when structure is sound (else the run is moot).
    layer_b: list[CheckResult] = []
    skipped: dict[str, str] = {}  # job -> why it did not run
    structural_ok = all(c.passed for c in structural)
    if structural_ok:
        outcome = await _judged_tests(worktree, targets, manifest, base, test_runner, watched, target)
        # What is judged is what was scanned: a test that writes into the worktree would change
        # the changeset after the scans ([G3]).
        after = changeset_manifest(worktree, target)
        moved = sorted(k for k in set(manifest) | set(after) if manifest.get(k) != after.get(k))
        moved += sorted(r for r in set(collect_all_changes(worktree)) - set(all_changes) - set(moved)
                        if not _interpreter_cache(r))
        # (The tests run on an export with the worktree hidden; this catches the rest — the jail
        # off, or a process editing the worktree while the gate ran.)
        layer_a.append(CheckResult(
            name="structural.tests_left_tree_unchanged", layer="A", passed=not moved,
            detail="" if not moved else (
                f"the changeset changed while the CI pipeline ran: {moved[:10]}. The pipeline judges the "
                "files as submitted; leave them untouched until it reports, and write test output under "
                "pytest's tmp_path."
            ),
        ))
        layer_b.extend(outcome.get("results", []))
        findings.extend(outcome.get("findings", []))
        layer_a.append(CheckResult(
            name="determinism", layer="A", passed=bool(outcome.get("deterministic", True)),
            detail=outcome.get("determinism_detail", ""),
        ))
        if watched is None:
            skipped["regression"] = "the test runner given to the CI pipeline runs the change's own tests only"
            skipped.update({CI_JOB_PREFIX + name: skipped["regression"] for name in declared})
    else:
        # The tests did not run: their jobs skip with the reason, and the failed structure fails the gate.
        before = [job for job in JOBS if any(_job_of(c.name) == job and not c.passed for c in structural)]
        skipped["tests"] = skipped["regression"] = (
            f"the {' and '.join(before)} job{'s' if len(before) > 1 else ''} failed; the tests run once "
            f"{'they pass' if len(before) > 1 else 'it passes'}")
        skipped.update({CI_JOB_PREFIX + name: skipped["tests"] for name in declared})

    # passed ⇔ no required job failed ∧ the change's own tests ran and passed (an untested run never
    # passes, §9.4; findings never enter this).
    jobs = _pipeline(layer_a, layer_b, skipped, declared)
    passed = _passed(jobs, declared)

    reason = "gate passed" if passed else _failure_reason(layer_a, layer_b, jobs)
    # Ruling B: a fault outside the change is said apart, so it is not charged to the submission.
    failing = [c.name for c in (*layer_a, *layer_b) if not c.passed]
    infra = set(failing) if failing and all(n.startswith("infrastructure.") for n in failing) else set()
    return GateReport(
        passed=passed, jobs=jobs, layer_a=layer_a, layer_b=layer_b, findings=findings,
        reason=reason, report_hash=_report_hash(layer_a, layer_b), manifest=manifest, base=base, declared=declared,
        infrastructure="" if not infra else "recurring" if infra & _INFRA_RECURRING else "passing",
    )


def _default_runner(worktree: Path, targets: dict[Path, set[int] | None],
                    tool_spec: ToolSpec, runner: Any | None = None, *,
                    target: ToolkitContract) -> tuple[TestRunner, dict]:
    """The gate's own test runner for this changeset, and the tools its return recorder watches.
    The per-package timeout is bound into the default runner only; an injected runner keeps its
    (worktree, test_paths) signature untouched. Derived from the touched changeset (like every other
    check), so it does not depend on the brief's advisory field. ``runner``: a ``StoppableRunner`` the
    pytest runs go through (the coder's run_ci), so a stop kills them."""
    watched = returns.watched_tools(worktree, targets, partial(_head_file, worktree))
    return partial(
        _default_test_runner, timeout_s=_gate_test_timeout(worktree, targets, target), masked=worktree,
        returns_tools=watched, validation=list(tool_spec.validation_data), target=target,
        **({"runner": runner} if runner is not None else {}),
    ), watched


async def _judged_tests(worktree: Path, targets: dict[Path, set[int] | None], manifest: dict[str, str],
                        base: str, test_runner: TestRunner, watched: dict | None,
                        target: ToolkitContract) -> dict:
    """Layer B on an export of the judged files (``manifest`` at ``base``), the worktree hidden: the
    change's tests, per environment, and with the default runner the earlier fast tests."""
    test_paths = sorted(str(p.relative_to(worktree)) for p in targets if _TEST_RE.search(str(p)))
    export_root = Path(tempfile.mkdtemp(prefix="gate-export-"))
    try:
        export = export_root / worktree.name
        try:
            _export_judged(worktree, manifest, export, base=base)
        except (ValueError, OSError, UnicodeError, subprocess.SubprocessError) as exc:
            return {"results": [CheckResult(
                name="layer_b.export", layer="B", passed=False,
                detail=f"the judged files could not be exported for the tests: {exc}",
            )], "deterministic": True}
        if watched is None:  # an injected runner: its own runs, no data sets fetched for them
            return await _run_layer_b(test_runner, export, test_paths, watched=watched, target=target)
        with _gate_run_cache() as cache:
            return await _run_layer_b(partial(test_runner, cache=cache), export, test_paths, watched=watched,
                                      target=target)
    finally:
        shutil.rmtree(export_root, ignore_errors=True)


class CiTestRun(NamedTuple):
    """What :func:`run_tests_job` reports: ``passed``, the ``tests`` and ``regression`` jobs and the
    toolkit's declared ones, and the checks those test runs computed (theirs, the return checks, and
    an environment that did not build for them)."""

    passed: bool
    jobs: list[GateJob]
    checks: list[CheckResult]


class CiStopped(Exception):
    """A :func:`run_tests_job` run its runner's stop ended before it finished."""


#: The pipeline's own jobs :func:`run_tests_job` runs (the toolkit's declared jobs run there too).
TEST_JOBS = ("tests", "regression")


def _computed_by_the_test_runs(name: str) -> bool:
    """A check the test runs themselves compute: the tests and regression jobs', the toolkit's declared
    jobs', the return checks (``layer_b.returns*``: what each tool the tests call returned and wrote,
    the minting job's runtime half) and an environment built for the runs (``layer_b.env.*``). Never a
    scan or a structural check."""
    return (_job_of(name) in TEST_JOBS or name.startswith(CI_JOB_PREFIX)
            or name.startswith(("layer_b.returns", "layer_b.env.")))


async def run_tests_job(worktree: Path, tool_spec: ToolSpec, *, runner: Any | None = None,
                        target: ToolkitContract | None = None) -> CiTestRun:
    """The CI pipeline's ``tests`` and ``regression`` jobs and the toolkit's declared jobs on
    ``worktree``, run by the code :func:`run_gate` runs (:func:`_default_runner`, :func:`_judged_tests`):
    the change's tests twice, each package's in the environment it names, the data sets and the
    throwaway store, no network, then each package's earlier fast tests and each declared job; reported
    with every check those runs compute
    (:func:`_computed_by_the_test_runs`). The coder's ``run_ci`` ([F33], [H13]); no scan, no
    structural and no change-scope check runs here. ``passed``: the tests job passed, the regression
    job and every declared job did not fail and every reported check passed.

    ``runner`` (an ``env_build.StoppableRunner``): its stop kills the pytest runs it starts, and a
    watch cancels this run so an environment build ends through the gate's own cancel handler
    (:func:`_gate_environment`); the run then raises :class:`CiStopped`.

    ``target``: the toolkit the change is to, the authoring session's (as :func:`run_gate`'s);
    ``None`` only for a run by hand (:func:`_target`)."""
    worktree = Path(worktree)
    target = _target(target)
    declared = tuple(job.name for job in declared_ci(target).jobs)
    async with _stops_with(runner, "the run"):
        targets = collect_targets(worktree, target)
        test_runner, watched = _default_runner(worktree, targets, tool_spec, runner, target=target)
        outcome = await _judged_tests(worktree, targets, changeset_manifest(worktree, target),
                                      _git(worktree, "rev-parse", "HEAD").strip(), test_runner, watched,
                                      target)
    determinism = CheckResult(name="determinism", layer="A", passed=bool(outcome.get("deterministic", True)),
                              detail=outcome.get("determinism_detail", ""))
    checks = [c for c in (determinism, *outcome.get("results", [])) if _computed_by_the_test_runs(c.name)]
    jobs = [j for j in _pipeline([], checks, {}, declared)
            if j.name in TEST_JOBS or j.name.startswith(CI_JOB_PREFIX)]
    passed = (all(j.status != "fail" for j in jobs) and any(j.name == "tests" and j.status == "pass" for j in jobs)
              and all(c.passed for c in checks))
    return CiTestRun(passed, jobs, checks)


def ci_run_limit_s(worktree: Path) -> int:
    """The longest :func:`run_tests_job` the configuration allows, in seconds, for a harness's tool-call
    limit: an environment build (``env_build.build``'s limit), the data sets' prefetch and three pytest
    runs, each of the configured per-run limit (:func:`_gate_test_timeout` before any package is touched:
    the prefetch's bound, the change's two runs, and the regression run as the margin), plus one stalled
    request past the prefetch's bound (its client's connect and read timeouts, one attempt each)."""
    import inspect

    from auto_research.sandbox.env_build import build

    from auto_research.env import runtime_timeouts
    from auto_research.store.ci import PREFETCH_READ_TIMEOUT_S

    import math

    return math.ceil(int(inspect.signature(build).parameters["timeout_s"].default)
                     + 4 * _gate_test_timeout(Path(worktree), {})
                     + runtime_timeouts().store_connect_s + PREFETCH_READ_TIMEOUT_S)


async def check_toolkit_ci_base() -> None:
    """Launch-time preflight ``toolkit_ci_base`` (no LLM; step 6 K3 follow-up, ruling C1): each job a
    declared toolkit's ``ci.yaml`` declares runs once on the toolkit's launch commit (its ``HEAD``),
    through the runner the CI pipeline runs a declared job with (:func:`_default_test_runner`: jailed, no
    network, the job's environment built from that commit's definition by :func:`_gate_environment`). A
    job that fails there, selects no test, or whose environment does not build refuses the launch,
    naming the toolkit, the job and its failing tests, so no coder is charged for a broken base. A
    declaration that did not read is ``toolkit_ci``'s to refuse."""
    from auto_research import toolkit_contract

    problems: list[str] = []
    for contract in toolkits():
        ci = (toolkit_contract.bound_ci() or {}).get(contract.name) or toolkit_contract.read_ci(contract)
        if ci.problem or not ci.jobs:
            continue
        commit = _git(contract.root, "rev-parse", "HEAD").strip()
        for check in await _declared_jobs_on_base(contract, ci.jobs):
            if not check.passed:
                problems.append(f"toolkit {contract.name}: its CI job {check.name.removeprefix(CI_JOB_PREFIX)} "
                                f"({contract.root / CI_FILE}) does not pass on the launch commit {commit[:12]}:\n"
                                f"{check.detail}")
    if problems:
        raise RuntimeError("\n\n".join(problems))


async def _declared_jobs_on_base(contract: ToolkitContract, jobs: tuple[CiJob, ...]) -> list[CheckResult]:
    """One check per job of ``jobs`` (``toolkit.<name>``), each run once on an export of ``contract``'s
    ``HEAD`` (:func:`_export_judged` with nothing judged), the live checkout hidden from the jail, the
    jobs grouped by environment as the CI pipeline groups them (:func:`_run_layer_b`)."""
    export_root = Path(tempfile.mkdtemp(prefix="ci-base-export-"))
    try:
        export = export_root / contract.root.name
        _export_judged(contract.root, {}, export, base="HEAD")
        groups: dict[str, list[CiJob]] = {}
        for job in jobs:
            groups.setdefault(str(job.env), []).append(job)
        checks: dict[str, CheckResult] = {}
        timeout_s = _gate_test_timeout(export, {}, contract)
        with _gate_run_cache() as cache:
            for env_id, group in groups.items():
                environment, error = await _gate_environment(export, env_id)
                if environment is None:
                    checks.update({job.report_name: CheckResult(
                        name=job.report_name, layer="B", passed=False,
                        detail=f"envs/{env_id}, which the job runs in, did not build: {error}") for job in group})
                    continue
                outcome = await _default_test_runner(
                    export, [], timeout_s=timeout_s, masked=contract.root, environment=environment,
                    target=contract, declared=tuple(group), on_base=True, cache=cache)
                results = outcome.get("results", [])
                checks.update({c.name: c for c in results if c.name.startswith(CI_JOB_PREFIX)})
                # A run stopped before the jobs (its store did not start, its data not fetched) fails each
                # with that reason.
                stopped = "; ".join(c.detail for c in results if not c.passed and not c.name.startswith(CI_JOB_PREFIX))
                for job in group:
                    checks.setdefault(job.report_name, CheckResult(
                        name=job.report_name, layer="B", passed=False, detail=stopped or "the job reported no outcome"))
        return [checks[job.report_name] for job in jobs]
    finally:
        shutil.rmtree(export_root, ignore_errors=True)


async def _run_layer_b(
    test_runner: TestRunner, export: Path, test_paths: list[str], *, watched: dict | None = None,
    target: ToolkitContract,
) -> dict:
    """Layer B per environment (B3c-2): each package's tests run in the environment its
    ``tool_config.yaml`` names, built from the judged definition in ``export`` into the gate's own
    conda dir (``agent_conda_dir()/gate``: never listed, reused while the definition is unchanged);
    tests of a package naming none run in the toolkit's default environment (contract
    ``default_env``), built the same way from the judged definition, so the live build and its record
    are never touched by unreviewed files. An injected runner gets no environment for a package
    naming none. The groups' outcomes are merged into one. With ``watched`` (the default runner's return recorder), each group watches only its own
    environment's tools: another environment's may not even import there.

    With the default runner (``watched`` given), each group also runs, once, the earlier fast tests
    (the toolkit contract's ``test_classes.fast``) of every package naming that environment, for
    regression (user rule 2026-11-04): :func:`_earlier_tests`; and each job the toolkit declares
    (``toolkit_contract.declared_ci``, bound at the launch) whose environment it is. An injected
    runner keeps its ``(worktree, test_paths)`` call."""
    # The default runner tests a package naming no environment in the default one, judged like any
    # other; an injected runner keeps `None` for it.
    default = target.default_env if watched is not None else None

    def runs_in(package: str) -> str | None:
        return _package_env(export / package) or default

    groups: dict[str | None, list[str]] = {}
    for path in test_paths:
        groups.setdefault(runs_in(path.split("/", 1)[0]), []).append(path)
    earlier: dict[str | None, list[str]] = {}
    declared: dict[str | None, list[CiJob]] = {}
    if watched is not None:
        for path in _earlier_tests(export, target):
            earlier.setdefault(runs_in(path.split("/", 1)[0]), []).append(path)
            groups.setdefault(runs_in(path.split("/", 1)[0]), [])
        for job in declared_ci(target).jobs:
            declared.setdefault(job.env, []).append(job)
            groups.setdefault(job.env, [])
    if list(groups) == [None] and not earlier and not declared:
        return await test_runner(export, test_paths)

    def own(env_id):
        if watched is None:
            return {}
        return {"returns_tools": {k: v for k, v in watched.items() if runs_in(v[0].split(".", 1)[0]) == env_id},
                "regression": earlier.get(env_id, []), "declared": tuple(declared.get(env_id, []))}
    merged: dict = {"results": [], "findings": [], "deterministic": True, "determinism_detail": ""}
    for env_id, paths in groups.items():
        if env_id is None:
            outcome = await test_runner(export, paths, **own(None))
        else:
            environment, error = await _gate_environment(export, env_id)
            if environment is None:
                outcome = {"results": [CheckResult(
                    name=f"layer_b.env.{env_id}", layer="B", passed=False,
                    detail=f"envs/{env_id} did not build, so "
                           + ("its package's tests" if paths else
                              "the earlier fast tests of the packages naming it" if earlier.get(env_id) else
                              "the toolkit's CI jobs that run in it")
                           + f" could not run: {error}",
                )], "deterministic": True}
            else:
                outcome = await test_runner(export, paths, environment=environment, **own(env_id))
        merged["results"] += outcome.get("results", [])
        merged["findings"] += outcome.get("findings", [])
        if not outcome.get("deterministic", True):
            merged["deterministic"] = False
            detail = f"[{f'env {env_id}' if env_id else 'default env'}] {outcome.get('determinism_detail', '')}"
            merged["determinism_detail"] = "; ".join(filter(None, (merged["determinism_detail"], detail)))
    return merged


def _earlier_tests(export: Path, target: ToolkitContract) -> list[str]:
    """Every package's ``tests/`` folder (the toolkit's layout), relative to ``export``. The runner
    selects their fast tests (the toolkit contract's ``test_classes.fast``) and leaves out the
    change's own test files, which ran already. The checks outside the packages (a support package's,
    such as the store helper's store-access check) run as the jobs the toolkit declares in its
    ``ci.yaml`` (step 6 K3), never found by folder."""
    return sorted(f"{p}/tests" for p in target.packages(export) if (export / p / "tests").is_dir())


async def _gate_environment(export: Path, env_id: str) -> tuple[Any | None, str]:
    """The environment ``envs/<env_id>`` of the judged files, built for the gate; or why not."""
    from auto_research.env import agent_conda_dir, conda_executable, declared_externals, human_environments
    from auto_research.sandbox.env_build import PACKAGE_ARCHIVE, StoppableRunner, build, read_definition

    import time

    from auto_research.sandbox.env_build import _remove_tree

    bases = human_environments()
    runner = StoppableRunner()
    gate_root = agent_conda_dir() / "gate"

    def _build():
        import fcntl

        definition = read_definition(export / "envs" / env_id)
        conda_dir = gate_root / definition.digest()[:16]
        gate_root.mkdir(parents=True, exist_ok=True)
        # One folder per definition digest: concurrent gates (a benchmark's trials) never move one
        # another's build while its tests run; one unused for a day is removed, under one lock so
        # two gates never prune and rebuild the same folder at once.
        with open(gate_root / ".prune.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            for old in gate_root.iterdir():
                try:
                    if old.is_dir() and old != conda_dir and time.time() - old.stat().st_mtime > 86400:
                        _remove_tree(old)
                except OSError:
                    pass
            conda_dir.mkdir(parents=True, exist_ok=True)
            os.utime(conda_dir)
        # The gate still builds the judged definition itself; the shared archive only spares the
        # downloads, each archived file checked by conda against the judged lock (D3b, [F30]).
        return build(definition, conda_dir=conda_dir,
                     conda_exe=conda_executable(), base_envs=bases,
                     externals=declared_externals(), runner=runner,
                     package_archive=agent_conda_dir() / PACKAGE_ARCHIVE), conda_dir
    def _reachable(built):
        # A derived environment with no activation of its own sources its base's, the human's init
        # script, which may lie where the jail binds nothing (this repository): a copy inside this
        # build's own folder (pruned with it), bound with it, written whole before it is used.
        import dataclasses
        import uuid

        environment, conda_dir = built
        if environment.activate is None or environment.activate.resolve().is_relative_to(conda_dir.resolve()):
            return environment
        data = environment.activate.read_bytes()
        copy = conda_dir / "activation-base" / hashlib.sha256(data).hexdigest()[:16] / environment.activate.name
        if not copy.is_file() or copy.read_bytes() != data:
            copy.parent.mkdir(parents=True, exist_ok=True)
            temp = copy.with_name(f".{copy.name}.{uuid.uuid4().hex}")
            temp.write_bytes(data)
            os.replace(temp, copy)
        return dataclasses.replace(environment, activate=copy)
    try:
        return _reachable(await asyncio.to_thread(_build)), ""
    except asyncio.CancelledError:
        runner.stop()
        raise
    except Exception as exc:  # noqa: BLE001 — a build failure is a failed Layer B, said to the coder
        return None, f"{type(exc).__name__}: {str(exc)[-800:]}"


def _failure_reason(layer_a: list[CheckResult], layer_b: list[CheckResult], jobs: list[GateJob]) -> str:
    failed = [c for c in (*layer_a, *layer_b) if not c.passed]
    if not failed:
        return "; ".join(f"{j.name}: {j.reason}" for j in jobs if j.status == "fail" or j.name == "tests")
    return "; ".join(f"{c.name}: {c.detail}" for c in failed[:6])

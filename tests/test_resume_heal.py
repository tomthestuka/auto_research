"""Deterministic tests for the authoring branch's safety at a launch and a resume.

Real git on a temp repo (no network, no LLM): `check_toolkit_branch_clean` raises the distinct
`ToolkitBranchUnclean` on a dirty tree (the launch refuses it, and since row K8 a resume refuses it
too, never resetting it: the root checkout moves only by the merge queue's fast-forward, so an edit
there is a person's), and the per-attempt base ref is persisted beside the ledger (a resume reopens a
link on it, row K8). The resume-time heal that reset a dirty root retired at row K8 (main's ruling Q2).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from auto_research.sandbox.merge_flow import (
    ToolkitBranchUnclean,
    _base_ref_path,
    _read_persisted_base_ref,
    check_toolkit_branch_clean,
)


def _git(root: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def _init_repo(root: Path, branch: str = "ai") -> str:
    """Init a repo on ``branch`` with one commit; return that commit sha."""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "checkout", "-q", "-b", branch)
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / "f.txt").write_text("v1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "c1")
    return _git(root, "rev-parse", "HEAD")


def test_base_ref_persist_roundtrip(tmp_path):
    run_dir = tmp_path / "run"
    (run_dir / "authoring").mkdir(parents=True)
    _base_ref_path(run_dir / "authoring").write_text("abc123", encoding="utf-8")
    assert _read_persisted_base_ref(run_dir) == "abc123"
    assert _read_persisted_base_ref(tmp_path / "absent") is None


def test_check_branch_clean_raises_unclean_on_dirty(tmp_path):
    root = tmp_path / "toolkit"
    _init_repo(root, branch="ai")
    (root / "f.txt").write_text("dirty\n")
    with pytest.raises(ToolkitBranchUnclean, match="f.txt"):
        check_toolkit_branch_clean(root, "ai")
    assert (root / "f.txt").read_text() == "dirty\n"  # named, never reset


def test_check_branch_clean_passes_when_clean(tmp_path):
    root = tmp_path / "toolkit"
    _init_repo(root, branch="ai")
    check_toolkit_branch_clean(root, "ai")              # no raise on a clean authoring branch


def test_a_runs_base_ref_lives_beside_the_ledger_not_in_the_coder_writable_folder(tmp_path):
    """F27: `runs/<run>/authoring` is writable to the Claude author's jail; a resume resets the
    branch to whatever the base-ref file says, so it is kept beside the ledger."""
    authoring = tmp_path / "runs" / "r1" / "authoring"
    authoring.mkdir(parents=True)
    path = _base_ref_path(authoring)
    assert path.parent == tmp_path / "ledgers" / "r1"
    assert authoring not in path.parents

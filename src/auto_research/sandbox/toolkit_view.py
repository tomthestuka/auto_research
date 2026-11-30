"""Pinned toolkit views (Phase 3 step 6, row K7; CLAUDE.md §9.7 Kind B, ruling Q1 2026-11-28).

An executing unit reads its toolkit at one commit from the start of a fresh turn to the start of the
next: the toolkit's tracked files at that commit, exported once (``git archive``) into
``<DATA_DIR>/toolkit_views/<checkout>-<path hash>/<commit>/`` and shared by every unit and run on the
data dir. The unit's REPL jail binds that folder read-only at the checkout's own path
(``jail.JailPolicy.views``), so its imports, tracebacks and ``__file__`` read as the checkout's while a
landing that fast-forwards the checkout changes nothing under the running turn; its registry reads its
manifests from the same folder (``ToolkitRegistry.pin``); its receipts stamp the commit (L26 closed).

Each view records who holds it, one empty file per owner under ``<commit>.pins/`` (the run's id, or
``pid-<n>`` for a process outside a run). :func:`release_views` drops an owner's marks at its run's end
and deletes every view nobody holds; :func:`prune_views` does the same at launch for owners no longer
running. Both, and every pin's create-and-mark, hold one ``flock`` on ``toolkit_views/.lock`` (separate
from a toolkit's landing lock, held through CI), so a prune never deletes a view another run pins at
that moment (ruling R1). Runtime git (P2 §9.9): a read-only export from the toolkit's object store.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import io
import os
import shutil
import subprocess
import tarfile
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

#: The folder under the runtime data dir that holds every view.
VIEWS_DIR = "toolkit_views"
#: The suffix of a view's folder of owner marks.
PINS = ".pins"


def views_root() -> Path:
    """Where every view lives: ``<DATA_DIR>/toolkit_views``."""
    from auto_research.env import runtime_data_dir

    return runtime_data_dir() / VIEWS_DIR


def default_owner() -> str:
    """The owner a view is held under outside a run: this process."""
    return f"pid-{os.getpid()}"


@contextlib.contextmanager
def _views_lock() -> Iterator[None]:
    """Hold the views' lock (an exclusive ``flock`` on ``toolkit_views/.lock``, released by the kernel
    when its holder exits): a pin's create-and-mark and a sweep's check-and-delete never interleave."""
    root = views_root()
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root / ".lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def _checkout_key(root: Path) -> str:
    resolved = Path(root).resolve()
    return f"{resolved.name}-{hashlib.sha256(str(resolved).encode()).hexdigest()[:12]}"


def view_path(root: Path, commit: str) -> Path:
    """The folder of ``root``'s view at ``commit`` (made or not)."""
    return views_root() / _checkout_key(root) / commit


def toolkit_view(root: Path, commit: str, *, owner: str | None = None) -> Path:
    """``root``'s tracked files at ``commit``, as a folder of their own (made at the first ask, then
    shared), marked held by ``owner`` (default :func:`default_owner`), under the views' lock. Raises
    ``RuntimeError`` when git cannot export the commit."""
    with _views_lock():
        return _made_and_marked(root, commit, owner)


def _made_and_marked(root: Path, commit: str, owner: str | None) -> Path:
    path = view_path(root, commit)
    pins = path.parent / f"{commit}{PINS}"
    pins.mkdir(parents=True, exist_ok=True)
    (pins / (owner or default_owner())).touch()  # held before it exists: a prune never takes it half-made
    if path.is_dir():
        return path
    done = subprocess.run(["git", "-C", str(root), "archive", "--format=tar", commit],
                          capture_output=True, timeout=300, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"the toolkit at {root} cannot export commit {commit[:12]}: "
                           f"{done.stderr.decode(errors='replace').strip()[:300]}")
    staging = path.parent / f".{commit}.{uuid.uuid4().hex}"
    listed = subprocess.run(["git", "-C", str(root), "ls-tree", "--name-only", commit],
                            capture_output=True, timeout=60, check=False)
    try:
        if listed.stdout.strip():  # an empty tree exports a header tarfile cannot read: an empty view
            with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
                archive.extractall(staging, filter="data")
        staging.mkdir(exist_ok=True)
        try:
            os.rename(staging, path)
        except OSError:
            if not path.is_dir():  # another process made it first: theirs stands
                raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return path


def _pid_dead(owner: str) -> bool:
    try:
        os.kill(int(owner[len("pid-"):]), 0)
    except ProcessLookupError:
        return True
    except (ValueError, PermissionError):
        return False
    return False


def _sweep(drop: Callable[[str], bool]) -> list[Path]:
    """Remove every owner mark ``drop`` names, then every view no mark holds, under the views' lock;
    the views removed."""
    with _views_lock():
        return _swept(drop)


def _swept(drop: Callable[[str], bool]) -> list[Path]:
    removed: list[Path] = []
    base = views_root()
    if not base.is_dir():
        return removed
    for checkout in base.iterdir():
        if not checkout.is_dir():
            continue
        for pins in [p for p in checkout.iterdir() if p.name.endswith(PINS) and p.is_dir()]:
            for mark in pins.iterdir():
                if drop(mark.name):
                    mark.unlink(missing_ok=True)
        for view in checkout.iterdir():
            if view.name.startswith(".") or view.name.endswith(PINS) or not view.is_dir():
                continue
            pins = checkout / f"{view.name}{PINS}"
            if pins.is_dir() and any(pins.iterdir()):
                continue
            shutil.rmtree(view, ignore_errors=True)
            if pins.is_dir():
                shutil.rmtree(pins, ignore_errors=True)
            removed.append(view)
    return removed


def release_views(owner: str) -> list[Path]:
    """``owner``'s run ended: its marks dropped, every view nobody holds deleted."""
    return _sweep(lambda name: name == owner)


def prune_views(is_dead: Callable[[str], bool]) -> list[Path]:
    """At launch: the marks of every owner no longer running dropped (a run ``is_dead`` names; a
    ``pid-<n>`` owner whose process is gone), every view nobody holds deleted."""
    return _sweep(lambda name: _pid_dead(name) if name.startswith("pid-") else is_dead(name))

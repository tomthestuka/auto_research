"""The run's one liveness fact (step 6b row L; user ruling 2026-12-07, round 3 (a)): a kernel lock.

A run's process holds an exclusive lock on ``<ledger_dir>/run.lock`` for its whole life (:func:`hold`); the
kernel releases it when the process ends, however it ends (a SIGKILL included), so "is the run running" is
the kernel's answer and never a recorded pid. A reader asks without taking the lock (:func:`held`), so no
reader can make a starting run find its lock taken.

```
 run process ── hold(run_id) ──► F_OFD_SETLK  (write lock, whole file; released with the open file)
 any reader  ── held(run_id) ──► F_OFD_GETLK  (asks whether a lock would conflict; takes nothing)
```

Linux open-file-description locks (``fcntl.F_OFD_SETLK`` / ``F_OFD_GETLK``): a lock belongs to the open
file, so a probe from another descriptor in the same process sees it too (unlike a classic POSIX record
lock, which a process never conflicts with and which any close of the file drops), and a probe takes
nothing (unlike ``flock``, whose only probe is a non-blocking attempt that a starting run would then find
taken). The descriptor is opened close-on-exec (``os.open``'s default, PEP 446), so no process the run
starts (a tool, a REPL, an SDK process) keeps the lock after the run's process is gone.

Wheels checked (§1): ``filelock`` 4.2 (``flock``; ``is_locked`` reports only its own object's state) and
``portalocker`` (``flock``/``lockf``) take a lock but offer no probe that takes nothing; the store's
``server.lock`` uses ``flock`` because its only readers are the store's own start and stop, never a
reader racing a start.

Residual: on an NFS data dir mounted ``local_lock=flock`` or ``local_lock=all`` the lock is per host.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import struct
import threading
from collections.abc import Iterator
from pathlib import Path

#: The lock's file name in the run's record folder.
LOCK = "run.lock"

#: ``struct flock`` on Linux (x86_64 and aarch64): l_type, l_whence, l_start, l_len, l_pid, padding.
_FLOCK = "hhqqi4x"

#: The locks this process holds, by path: ``[descriptor, depth]`` (re-entrant within the process).
_HELD: dict[Path, list[int]] = {}
_TABLE = threading.Lock()


class RunStillRunning(RuntimeError):
    """Another process holds the run's lock: the run is running there."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        super().__init__(f"run {run_id} is still running in another process")


def lock_path(run_id: str) -> Path:
    """The run's lock file (``run.lock`` in its record folder, ``sandbox.workspace.ledger_dir``)."""
    from auto_research.sandbox.workspace import ledger_dir

    return ledger_dir(run_id) / LOCK


def lock_beside(run_directory: Path) -> Path:
    """The lock of the run whose workspace is ``run_directory`` (``<runtime>/runs/<id>``), derived from the
    path alone as ``sandbox.workspace.record_beside`` derives a record (a trial's run under another runtime
    dir included), creating nothing."""
    return run_directory.parent.parent / "ledgers" / run_directory.name / LOCK


def _flock(kind: int) -> bytes:
    return struct.pack(_FLOCK, kind, os.SEEK_SET, 0, 0, 0)


@contextlib.contextmanager
def hold(run_id: str) -> Iterator[None]:
    """Hold ``run_id``'s lock until the outermost exit (re-entrant within this process; usable around async
    code: it never blocks). Raises :class:`RunStillRunning` when another process holds it."""
    path = lock_path(run_id).resolve()
    with _TABLE:
        entry = _HELD.get(path)
        if entry is not None:
            entry[1] += 1
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
            try:
                fcntl.fcntl(fd, fcntl.F_OFD_SETLK, _flock(fcntl.F_WRLCK))
            except OSError as exc:
                os.close(fd)
                if exc.errno in (errno.EAGAIN, errno.EACCES):
                    raise RunStillRunning(run_id) from None
                raise
            _HELD[path] = entry = [fd, 1]
    try:
        yield
    finally:
        with _TABLE:
            entry[1] -= 1
            if entry[1] == 0:
                del _HELD[path]
                os.close(entry[0])  # the lock goes with its open file


def held_at(path: Path) -> bool:
    """Whether some process (this one included) holds the lock at ``path``; reads, takes nothing, creates
    nothing (no file: no run has held it)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    try:
        answer = fcntl.fcntl(fd, fcntl.F_OFD_GETLK, _flock(fcntl.F_WRLCK))
    finally:
        os.close(fd)
    return struct.unpack(_FLOCK, answer)[0] != fcntl.F_UNLCK


def held(run_id: str) -> bool:
    """Whether ``run_id`` is running: its lock is held (:func:`held_at`)."""
    return held_at(lock_path(run_id))


def gone(run_id: str) -> bool:
    """Whether ``run_id`` is known to have ended here: its lock file exists and nobody holds it. A run with
    no lock file in this runtime dir (one of another runtime dir sharing a store or a toolkit, or one from
    before the lock) is not known to have ended, so a sweep leaves what it holds alone."""
    path = lock_path(run_id)
    return path.exists() and not held_at(path)


__all__ = ["LOCK", "RunStillRunning", "gone", "held", "held_at", "hold", "lock_beside", "lock_path"]

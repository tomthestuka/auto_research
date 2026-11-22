"""Collision-free loopback ports for tests that start real servers, under ``pytest -n N`` and across
concurrent pytest sessions on one host.

A port is claimed with a non-blocking ``flock`` on ``<tmp>/ar-test-ports/<port>``, held until the
process exits, so no other test process (an xdist worker or another session) picks it. Ports lie in
20000-31999, below the kernel's ephemeral range, so no outgoing connection takes one; a port some
other program holds is skipped by a bind check. Each process starts at a different place in the range."""
from __future__ import annotations

import fcntl
import os
import socket
import tempfile
from pathlib import Path

_LOW, _HIGH = 20000, 32000
_DIR = Path(tempfile.gettempdir()) / "ar-test-ports"
_claimed: list[int] = []  # file descriptors, kept open for the process's life
_next: int | None = None


def _held(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def _claim(port: int) -> bool:
    fd = os.open(_DIR / str(port), os.O_CREAT | os.O_RDWR, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    _claimed.append(fd)
    return True


def free_ports(n: int) -> list[int]:
    global _next
    _DIR.mkdir(exist_ok=True, mode=0o777)
    if _next is None:
        _next = _LOW + (os.getpid() * 97) % (_HIGH - _LOW)
    out: list[int] = []
    for _ in range(_HIGH - _LOW):
        if len(out) == n:
            break
        port, _next = _next, _next + 1 if _next + 1 < _HIGH else _LOW
        if _claim(port) and not _held(port):
            out.append(port)
    if len(out) < n:
        raise RuntimeError("no free test ports left in 20000-31999")
    return out

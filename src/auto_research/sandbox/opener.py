"""A unit's opener (Phase 3 step 3, L1c): the unit's in-process reads answered inside its jail.

The runtime reads files for a unit (``read_file``, ``list_dir``, the hashing of a call's inputs, the
check that a product is reachable). Deciding those reads by a path rule in this process saw a
different filesystem from the one the unit's processes see ([F29] ``/tmp``, [F35] spellings, links
resolved on the host). The opener moves the decision into the unit's own mount view: one persistent
process per unit, inside a jail built from the unit's reach (``jail.unit_policy(kind="opener")``:
every bind read-only, the unit's ``/tmp`` too, no network, no home, an empty environment), on the
host's ``/usr/bin/python3`` with the standard library only (``-I -S``), so it mounts nothing beyond
the reach.

It resolves a path in that view and hands the open file back as a **file descriptor** (SCM_RIGHTS
over a socketpair): the runtime reads, pages and hashes the bytes itself, with its own code, so a
receipt still hashes the bytes the runtime read. A folder's listing is computed inside, so no host
traversal follows a link planted in a folder the unit writes.

What it answers: a path inside one of the unit's roots or its ``/tmp``, as the kernel resolves it in
the jail (a link to a place outside the reach resolves to nothing there). The system folders the
interpreter needs (``/usr``, ``/etc``, ``/proc``, ``/dev``) are mounted but never answered. The check
reads the opened object's own path (``/proc/self/fd``), so a link swapped in between cannot redirect
it. Every refusal is ``ENOENT``: outside the reach, a path is absent.

It mounts and answers **only the unit's reach** (ruling 2026-11-22): a path the unit's REPL or shell
mounts beyond it (an environment's prefix, a built ``ar-*`` environment, the bytecode cache, the
run's ``authoring/``) is absent here, so [F35] (one spelling readable by every process of the unit)
holds for paths inside the reach only. A root that does not exist when it starts stays unbound until
it restarts: the runtime makes the folders it owns first (``units.make_runtime_roots``).

A call that does not return within :data:`OPENER_TIMEOUT_S` (a hung network mount) raises
``TimeoutError``; the process is killed and the next call starts a fresh one. The process ends at end
of input on its socket (:meth:`Opener.close`, or this process gone) and with this process (bwrap
``--die-with-parent``). That signal fires when the *thread* that spawned bwrap exits (Linux
``PR_SET_PDEATHSIG``), so every opener is spawned from one long-lived thread of this process
(:data:`_SPAWNER`): a start from a short-lived thread (an executor's, a test's) leaves it running.

The API L1d switches the readers onto: :meth:`Opener.open`, :meth:`Opener.stat`,
:meth:`Opener.list`, :meth:`Opener.listing`. Each raises ``OSError`` (with its errno, so
``FileNotFoundError``, ``IsADirectoryError``, ``NotADirectoryError``) as a host read would.
"""

from __future__ import annotations

import json
import os
import socket
import stat as stat_module
import struct
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable, Literal

#: The interpreter the opener runs on: the host's, standard library only (ruling 7, 2026-11-22).
OPENER_PYTHON = "/usr/bin/python3"

#: A call not answered by then (a hung mount) raises ``TimeoutError`` and restarts the opener: the
#: bound ``read_file`` already answers within (``agents.react._READ_TIMEOUT_S``).
OPENER_TIMEOUT_S = 60

#: Most files a folder listing names, as ``provenance.store._MAX_LISTED_FILES``.
MAX_LISTED_FILES = 20_000

#: The opener's program. Requests are JSON lines on fd 0 (the socket); each answer is a 4-byte length
#: and a JSON body, an opened file's descriptor riding on it. Standard library only.
_SERVER = r'''
import base64, errno, json, os, socket, stat, struct, sys

ROOTS = tuple(json.loads(sys.argv[1]))
MAX_LISTED = int(sys.argv[2])
sock = socket.socket(fileno=0)
lines = sock.makefile("rb")


def inside(real):
    return any(real == root or real.startswith(root.rstrip("/") + "/") for root in ROOTS)


def absent(path):
    return OSError(errno.ENOENT, os.strerror(errno.ENOENT), path)


def resolve(path):
    """An O_PATH descriptor of what ``path`` names in this view, and its own path; refused outside."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise OSError(errno.EINVAL, "a path must be absolute", str(path))
    fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    try:
        real = os.readlink("/proc/self/fd/%d" % fd)
        if not inside(real):
            raise absent(path)
    except BaseException:
        os.close(fd)
        raise
    return fd, real


def reopen(fd, flags):
    return os.open("/proc/self/fd/%d" % fd, flags | os.O_CLOEXEC)


def kind_of(mode):
    return "file" if stat.S_ISREG(mode) else "dir" if stat.S_ISDIR(mode) else "other"


def listing(dfd):
    rows = []
    for top, _dirs, files, topfd in os.fwalk(".", dir_fd=dfd, follow_symlinks=False):
        for name in files:
            try:  # followed as the kernel resolves it here, and answered only inside the roots
                fd = os.open(name, os.O_PATH | os.O_CLOEXEC, dir_fd=topfd)
                try:
                    if not inside(os.readlink("/proc/self/fd/%d" % fd)):
                        continue
                    st = os.fstat(fd)
                finally:
                    os.close(fd)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                rows.append("%s\t%d\t%d" % (os.path.normpath(os.path.join(top, name)), st.st_size, st.st_mtime_ns))
                if len(rows) > MAX_LISTED:
                    raise OSError(errno.EFBIG, "holds more than %d files" % MAX_LISTED)
    return "\n".join(sorted(rows)).encode("utf-8", "surrogateescape")


def answer(request):
    op, path = request.get("op"), request.get("path")
    fd, real = resolve(path)
    try:
        st = os.fstat(fd)
        if op == "stat":
            link = stat.S_ISLNK(os.lstat(path).st_mode)
            return {"path": real, "kind": kind_of(st.st_mode), "link": link,
                    "size": st.st_size, "mtime_ns": st.st_mtime_ns}, None
        if op == "open":
            if stat.S_ISDIR(st.st_mode):
                raise OSError(errno.EISDIR, os.strerror(errno.EISDIR), path)
            if not stat.S_ISREG(st.st_mode):
                raise OSError(errno.EINVAL, "not a regular file", path)
            return {"path": real}, reopen(fd, os.O_RDONLY)
        if op in ("list", "listing"):
            if not stat.S_ISDIR(st.st_mode):
                raise OSError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), path)
            dfd = reopen(fd, os.O_RDONLY | os.O_DIRECTORY)
            try:
                if op == "list":
                    return {"path": real, "names": sorted(os.listdir(dfd))}, None
                return {"path": real, "listing": base64.b64encode(listing(dfd)).decode("ascii")}, None
            finally:
                os.close(dfd)
        raise OSError(errno.EINVAL, "unknown operation %r" % (op,))
    finally:
        os.close(fd)


while True:
    line = lines.readline()
    if not line:
        break
    sent = None
    try:
        body, sent = answer(json.loads(line))
    except OSError as exc:
        body = {"errno": exc.errno, "error": exc.strerror or str(exc)}
    except Exception as exc:
        body = {"errno": errno.EINVAL, "error": "%s: %s" % (type(exc).__name__, exc)}
    data = json.dumps(body).encode()
    frame = struct.pack("!I", len(data)) + data
    try:
        if sent is None:
            sock.sendall(frame)
        else:
            done = socket.send_fds(sock, [frame], [sent])
            if done < len(frame):
                sock.sendall(frame[done:])
    finally:
        if sent is not None:
            os.close(sent)
'''


#: The one thread every opener is spawned from, alive for this process's life: bwrap's
#: ``--die-with-parent`` follows the spawning thread, not the process (L1d review, F2).
_SPAWNER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="opener-spawn")


def _whole(frame: bytes) -> bool:
    """Whether ``frame`` holds its 4-byte length and that many bytes."""
    return len(frame) >= 4 and len(frame) >= 4 + struct.unpack("!I", frame[:4])[0]


@dataclass(frozen=True)
class Opened:
    """A file the opener opened: ``file`` reads it (binary; close it, or use this as a context
    manager), ``path`` is where it is in the unit's view (``/tmp/...`` for the unit's ``/tmp``)."""

    file: BinaryIO
    path: str

    def __enter__(self) -> BinaryIO:
        return self.file

    def __exit__(self, *_: object) -> None:
        self.file.close()


@dataclass(frozen=True)
class Stat:
    """What a path names in the unit's view: ``path`` resolved there, ``kind`` (``file`` a regular
    file, ``dir``, ``other``), ``link`` (the path named is itself a symlink), size and mtime."""

    path: str
    kind: Literal["file", "dir", "other"]
    link: bool
    size: int
    mtime_ns: int


class Opener:
    """One unit's opener process (module text). Thread-safe: one call at a time. Started at its
    first call, or by :meth:`start` (a unit's start, ``graph.runtime.start_seat_backends``); a call
    after a timeout or a dead process starts a fresh one."""

    def __init__(self, policy, *, label: str = "opener") -> None:
        from auto_research.sandbox.jail import JailPolicy

        if not isinstance(policy, JailPolicy) or policy.network or policy.home or policy.rw or not policy.tmp_readonly:
            raise ValueError("an opener runs only under an opener policy (jail.unit_policy(kind='opener'))")
        self.policy = policy
        self.label = label
        #: What it answers inside: each bound root as the jail binds it (resolved), and ``/tmp``.
        self.roots: tuple[str, ...] = (*dict.fromkeys(str(Path(entry).resolve()) for entry in policy.ro), "/tmp")
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._sock: socket.socket | None = None
        #: Whether its ``/tmp`` is its own (made at its start, removed at :meth:`close`), not its unit's.
        self.owns_tmp = False

    @classmethod
    def for_unit(cls, *, read: Iterable[str | Path], write: Iterable[str | Path] = (),
                 tmp: str | Path | None, label: str = "opener") -> "Opener":
        """The opener of a unit whose reach reads ``read`` and writes ``write`` (both bound read-only
        here), with the unit's ``tmp`` as its ``/tmp`` (read-only); unstarted. ``tmp=None`` (a unit
        with no process that writes a ``/tmp``: the reviewer, the lead): an empty one of its own, made
        at its start and removed at :meth:`close`."""
        import tempfile
        import uuid

        from auto_research.sandbox import jail

        own = tmp is None
        if own:  # made at the start, so an opener never started leaves nothing behind
            tmp = Path(tempfile.gettempdir()) / "auto_research-jail-tmp" / f"opener-{uuid.uuid4().hex[:16]}"
        policy = jail.unit_policy(kind="opener", read=tuple(map(str, read)), write=tuple(map(str, write)),
                                  tmp=tmp, home=None, label=label)
        opener = cls(policy, label=label)
        opener.owns_tmp = own
        return opener

    @property
    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        """Start the process (idempotent). Raises when the interpreter is absent or the jail fails."""
        with self._lock:
            self._start()

    def _start(self) -> None:
        if self.is_alive:
            return
        self._stop()
        if not os.access(OPENER_PYTHON, os.X_OK):
            raise RuntimeError(f"the opener runs on {OPENER_PYTHON}, which is absent or not executable here")
        from auto_research.sandbox import jail

        if self.owns_tmp:
            jail._owned_private_dir(jail._owned_private_dir(Path(self.policy.tmp).parent) / Path(self.policy.tmp).name)
        else:
            Path(self.policy.tmp).mkdir(parents=True, exist_ok=True)
        argv, env = jail.command(self.policy, [OPENER_PYTHON, "-I", "-S", "-c", _SERVER,
                                               json.dumps(self.roots), str(MAX_LISTED_FILES)], env={})
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            # It ends at end of input on its socket (``close``, or this process gone) and with this
            # process (bwrap ``--die-with-parent``); a call that finds it dead starts another.
            self._proc = _SPAWNER.submit(
                subprocess.Popen, argv, stdin=theirs, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                env=env, cwd="/", close_fds=True).result()
        except BaseException:
            ours.close()
            raise
        finally:
            theirs.close()
        ours.settimeout(OPENER_TIMEOUT_S)
        self._sock = ours

    def close(self) -> None:
        """Stop the process now and remove its own ``/tmp``. Never waits for a call in flight: the
        process is killed first, so that call ends (it raises ``OSError``) and the lock frees."""
        try:
            if not self._lock.acquire(blocking=False):
                proc, sock = self._proc, self._sock
                if proc is not None and proc.poll() is None:
                    proc.kill()
                if sock is not None:  # wakes the call's read even when the kill cannot land (a hung mount)
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                self._lock.acquire()
            try:
                self._stop()
            finally:
                self._lock.release()
        finally:
            if self.owns_tmp:
                import shutil

                shutil.rmtree(self.policy.tmp, ignore_errors=True)

    def _stop(self) -> None:
        sock, proc, self._sock, self._proc = self._sock, self._proc, None, None
        if sock is not None:
            sock.close()  # end of input: the opener's loop ends
        if proc is not None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:  # stuck in the kernel (a hung mount): left to end
                    pass
            if proc.stderr is not None:
                proc.stderr.close()

    def _call(self, op: str, path: str | Path) -> tuple[dict, int | None]:
        request = (json.dumps({"op": op, "path": os.fspath(path)}) + "\n").encode()
        with self._lock:
            self._start()
            assert self._sock is not None
            frame, fds = b"", []
            try:
                self._sock.sendall(request)
                frame, fds, _flags, _ = socket.recv_fds(self._sock, 1 << 16, 1)
                while not _whole(frame):
                    more = self._sock.recv(1 << 20)
                    if not more:
                        break
                    frame += more
            except OSError as exc:  # a timeout (a hung mount) or a dead process
                for fd in fds:
                    os.close(fd)
                said = self._kill()
                if isinstance(exc, TimeoutError):
                    raise TimeoutError(f"the opener did not answer for {os.fspath(path)} in {OPENER_TIMEOUT_S} s "
                                       "(a hung mount?); it starts afresh at the next call") from None
                raise OSError(f"the opener failed ({exc}){': ' + said if said else ''}") from None
            if not _whole(frame):
                for fd in fds:
                    os.close(fd)
                said = self._kill()
                raise OSError(f"the opener ended without an answer{': ' + said if said else ''}")
        body = json.loads(frame[4:4 + struct.unpack("!I", frame[:4])[0]])
        fd = fds[0] if fds else None
        for extra in fds[1:]:
            os.close(extra)
        if "errno" in body:
            if fd is not None:
                os.close(fd)
            number = body["errno"]
            raise OSError(number, body["error"], os.fspath(path)) if number else OSError(body["error"])
        return body, fd

    def _kill(self) -> str:
        """Kill the process now; what it wrote to stderr, if it ended by itself."""
        proc = self._proc
        said = ""
        if proc is not None and proc.poll() is not None and proc.stderr is not None:
            try:
                said = proc.stderr.read(4000).decode("utf-8", "replace").strip()
            except (OSError, ValueError):
                pass
        if proc is not None and proc.poll() is None:
            proc.kill()
        self._stop()
        return said

    def open(self, path: str | Path) -> Opened:
        """``path`` opened for reading, a regular file only (a folder raises ``IsADirectoryError``,
        a FIFO or a device ``OSError``, never blocking); the caller closes the file."""
        body, fd = self._call("open", path)
        if fd is None:
            raise OSError(f"the opener answered {os.fspath(path)} without a file")
        return Opened(file=os.fdopen(fd, "rb"), path=body["path"])

    def stat(self, path: str | Path) -> Stat:
        """What ``path`` names (followed), and whether the path itself is a link."""
        body, _ = self._call("stat", path)
        return Stat(path=body["path"], kind=body["kind"], link=bool(body["link"]),
                    size=int(body["size"]), mtime_ns=int(body["mtime_ns"]))

    def list(self, path: str | Path) -> list[str]:
        """The names in folder ``path``, sorted."""
        return list(self._call("list", path)[0]["names"])

    def listing(self, path: str | Path) -> bytes:
        """Folder ``path``'s (relative name, size, mtime) rows, sorted, as
        ``provenance.store._listing`` writes them (regular files, links to them followed, folder
        links not descended); more than :data:`MAX_LISTED_FILES` files raise ``OSError``."""
        import base64

        return base64.b64decode(self._call("listing", path)[0]["listing"])


def check_opener_available() -> None:
    """Launch check ``opener_available``: an opener starts in a jail on this host and does what every
    unit's reads need of it (step 3): opens a file and hands its descriptor back, which is read here
    (``socket.send_fds``, Python 3.9+ on the host's interpreter), and lists a folder."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="ar-opener-check-") as folder:
        root = Path(folder) / "root"
        (root / "sub").mkdir(parents=True)
        (root / "probe.txt").write_bytes(b"opener-check\n")
        opener = Opener.for_unit(read=(root,), tmp=None, label="opener-check")
        try:
            with opener.open(root / "probe.txt") as handle:
                if handle.read() != b"opener-check\n":
                    raise RuntimeError("the file it handed back does not read as written")
            if opener.list(root) != ["probe.txt", "sub"]:
                raise RuntimeError("its folder listing does not match the folder")
        except (OSError, RuntimeError) as exc:
            raise RuntimeError(f"a unit's opener does not run on this host ({exc}); every unit's reads go "
                               f"through one ({OPENER_PYTHON} in the jail)") from None
        finally:
            opener.close()


__all__ = ["MAX_LISTED_FILES", "OPENER_PYTHON", "OPENER_TIMEOUT_S", "Opened", "Opener", "Stat",
           "check_opener_available"]

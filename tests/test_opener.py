"""A unit's opener (``sandbox.opener``, Phase 3 step 3, L1c): its in-process reads answered inside its
jail, the opened file handed back as a descriptor.

Real ``bwrap`` and the host's ``/usr/bin/python3`` (``slow``), but for the policy refusal: what the
kernel answers in the unit's view is the thing under test, so nothing here stands in for it."""

from __future__ import annotations

import os
import signal
import time
from pathlib import Path

import pytest

from auto_research.sandbox import jail
from auto_research.sandbox.opener import Opener


def test_an_opener_runs_only_under_an_opener_policy(tmp_path):
    """A shell's policy (writable roots, network, a home) is refused: the opener reads, nothing more."""
    shell = jail.unit_policy(kind="shell", read=(), write=(str(tmp_path / "w"),), tmp=tmp_path / "t",
                             home=tmp_path / "h")
    with pytest.raises(ValueError, match="opener policy"):
        Opener(shell)


needs_jail = pytest.mark.skipif(not jail.jail_available()[0], reason="bwrap cannot run on this host")


@pytest.fixture
def unit(tmp_path):
    """A unit's places: ``read`` (a folder it reads), ``own`` (one it writes, bound read-only here),
    ``tmp`` (its /tmp), and ``outside`` (in no root); its opener, closed after."""
    places = {name: tmp_path / name for name in ("read", "own", "tmp", "outside")}
    for folder in places.values():
        folder.mkdir()
    opener = Opener.for_unit(read=(places["read"],), write=(places["own"],), tmp=places["tmp"])
    yield places, opener
    opener.close()


@pytest.mark.slow
@needs_jail
def test_a_file_is_opened_in_the_units_view_and_read_here(unit):
    places, opener = unit
    data = os.urandom(3 << 20)  # larger than one socket buffer: the descriptor carries it, not the pipe
    (places["read"] / "data.bin").write_bytes(data)
    (places["tmp"] / "scratch.txt").write_text("from the shell\n")
    with opener.open(places["read"] / "data.bin") as handle:
        assert handle.read() == data
    opened = opener.open("/tmp/scratch.txt")  # the unit's /tmp, spelled as the unit spells it
    with opened as handle:
        assert opened.path == "/tmp/scratch.txt" and handle.read() == b"from the shell\n"
    with opener.open(places["own"] / ".." / "read" / "data.bin") as handle:
        assert handle.read(4) == data[:4]


@pytest.mark.slow
@needs_jail
def test_a_fifo_a_folder_and_a_relative_path_are_refused_without_blocking(unit):
    places, opener = unit
    os.mkfifo(places["own"] / "pipe")  # nobody writes it: an open for reading would block forever
    started = time.monotonic()
    with pytest.raises(OSError, match="not a regular file"):
        opener.open(places["own"] / "pipe")
    assert time.monotonic() - started < 5
    assert opener.stat(places["own"] / "pipe").kind == "other"
    with pytest.raises(IsADirectoryError):
        opener.open(places["read"])
    with pytest.raises(OSError, match="absolute"):
        opener.open("read/x")


@pytest.mark.slow
@needs_jail
def test_a_path_outside_the_reach_is_absent_however_it_is_spelled(unit):
    """Outside its roots, a path is absent: a folder in no root, a link a unit planted in its own
    folder pointing there, and the system folders its interpreter needs (mounted, never answered)."""
    places, opener = unit
    (places["outside"] / "secret.txt").write_text("not yours\n")
    (places["own"] / "planted").symlink_to(places["outside"] / "secret.txt")
    (places["read"] / "fine.txt").write_text("inside\n")
    (places["own"] / "inward").symlink_to(places["read"] / "fine.txt")
    for path in (places["outside"] / "secret.txt", places["own"] / "planted", Path("/etc/hostname"),
                 Path("/usr/bin/python3"), Path(__file__)):
        with pytest.raises(FileNotFoundError):
            opener.open(path)
        with pytest.raises(FileNotFoundError):
            opener.stat(path)
    with opener.open(places["own"] / "inward") as handle:  # a link that stays inside is followed
        assert handle.read() == b"inside\n"
    seen = opener.stat(places["own"] / "inward")
    assert seen.link and seen.kind == "file" and seen.path == str((places["read"] / "fine.txt").resolve())


@pytest.mark.slow
@needs_jail
def test_a_folder_is_listed_inside_the_jail_as_the_receipt_store_lists_it(unit):
    from auto_research.provenance.store import _listing

    places, opener = unit
    folder = places["read"]
    (folder / "a.txt").write_text("a")
    (folder / "sub").mkdir()
    (folder / "sub" / "b.txt").write_text("bb")
    (folder / ".hidden").write_text("c")
    assert opener.listing(folder) == _listing(folder)  # the same rows, before any link is planted
    assert opener.list(folder) == [".hidden", "a.txt", "sub"]
    (places["outside"] / "big.bin").write_bytes(b"x" * 1000)
    (folder / "out").symlink_to(places["outside"] / "big.bin")
    assert b"out\t" not in opener.listing(folder)  # a link leaving the reach lists nothing
    with pytest.raises(NotADirectoryError):
        opener.list(folder / "a.txt")


@pytest.mark.slow
@needs_jail
def test_an_opener_that_hangs_times_out_and_starts_afresh(unit, monkeypatch):
    """A hung mount, stood in for by stopping the opener's process: the call raises TimeoutError within
    the bound, and the next call answers from a new process."""
    from auto_research.sandbox import opener as opener_module
    from auto_research.sandbox.persistent import _descendant_pids

    places, opener = unit
    monkeypatch.setattr(opener_module, "OPENER_TIMEOUT_S", 2)
    (places["read"] / "x.txt").write_text("x")
    assert opener.stat(places["read"] / "x.txt").kind == "file"
    first = opener._proc.pid
    stopped = [pid for pid in (first, *_descendant_pids(first))]
    for pid in stopped:
        os.kill(pid, signal.SIGSTOP)
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="did not answer"):
        opener.stat(places["read"] / "x.txt")
    assert time.monotonic() - started < 10
    for pid in stopped:  # killed already; a stopped process is reaped once continued
        try:
            os.kill(pid, signal.SIGCONT)
        except ProcessLookupError:
            pass
    assert opener.stat(places["read"] / "x.txt").kind == "file" and opener._proc.pid != first


@pytest.mark.slow
@needs_jail
def test_the_launch_check_starts_an_opener():
    from auto_research.sandbox.opener import check_opener_available

    check_opener_available()


@pytest.mark.slow
@needs_jail
def test_a_close_never_waits_for_a_call_in_flight(unit):
    """Teardown closes an opener whose call hangs (stood in for by a stopped process) at once: the
    call raises, the process is gone, and an opener of its own /tmp removes it."""
    import threading

    from auto_research.sandbox.persistent import _descendant_pids

    places, _ = unit
    opener = Opener.for_unit(read=(places["read"],), tmp=None)
    (places["read"] / "x.txt").write_text("x")
    opener.stat(places["read"] / "x.txt")
    own_tmp = Path(opener.policy.tmp)
    assert opener.owns_tmp and own_tmp.is_dir()
    for pid in (opener._proc.pid, *_descendant_pids(opener._proc.pid)):
        os.kill(pid, signal.SIGSTOP)
    raised: list[BaseException] = []

    def call():
        try:
            opener.stat(places["read"] / "x.txt")
        except BaseException as exc:  # noqa: BLE001 — what the call ended with is the assertion
            raised.append(exc)

    thread = threading.Thread(target=call)
    thread.start()
    time.sleep(0.3)  # the call is in flight, holding the lock
    started = time.monotonic()
    opener.close()
    thread.join(timeout=10)
    assert time.monotonic() - started < 5, "the close waited for the call in flight"
    assert raised and isinstance(raised[0], OSError), raised
    assert not opener.is_alive and not own_tmp.exists()

"""What the runtime receipts through a unit's opener (Phase 3 step 3, L1d): the inputs a call names,
hashed in the unit's own view and spelling, each unit's view apart from another's.

Every opener here is real (a jailed process on the host's python3, ``sandbox.opener``): the unit's
view is the thing under test. The ones that stop an opener or wait on purpose are ``slow``."""

from __future__ import annotations

import asyncio
import hashlib
import os
import signal
import threading
import time
from pathlib import Path

import pytest

from auto_research.provenance import ReceiptStore
from auto_research.provenance import store as store_module
from auto_research.provenance.capture import inputs_before, receipt_call
from auto_research.sandbox import jail
from auto_research.sandbox.opener import Opener
from tests.fixtures.toolkit import RECORDED_COMMIT
from tests.doubles import FakeRegistry
from tests.doubles import FakeSandbox

pytestmark = pytest.mark.skipif(not jail.jail_available()[0], reason="bwrap cannot run on this host")

TICK = 1_700_000_000_000_000_000  # one mtime for both units' files (ns)


@pytest.fixture
def openers():
    made: list[Opener] = []

    def make(**kwargs) -> Opener:
        made.append(Opener.for_unit(**kwargs))
        return made[-1]

    yield make
    for opener in made:
        opener.close()


def test_two_units_tmp_files_of_one_size_and_mtime_are_hashed_apart(tmp_path, openers):
    """The run's one receipt store hashes every unit's inputs; each unit spells its own /tmp as /tmp,
    so the input cache is keyed by the unit's view too (L1d review F1): unit b never gets unit a's hash."""
    store = ReceiptStore(tmp_path / "receipts")
    units = []
    for name, data in (("a", b"AAAA"), ("b", b"BBBB")):
        (tmp_path / name).mkdir()
        tmp = tmp_path / f"tmp_{name}"
        tmp.mkdir()
        (tmp / "x.txt").write_bytes(data)
        os.utime(tmp / "x.txt", ns=(TICK, TICK))
        units.append(openers(read=(), write=(tmp_path / name,), tmp=tmp, label=f"opener-{name}"))
    first = store.hash_input(Path("/tmp/x.txt"), opener=units[0])
    second = store.hash_input(Path("/tmp/x.txt"), opener=units[1])
    assert str(first.path) == str(second.path) == "/tmp/x.txt"
    assert first.sha256 == hashlib.sha256(b"AAAA").hexdigest()
    assert second.sha256 == hashlib.sha256(b"BBBB").hexdigest()
    # The same unit asking again is served from its own cache entry.
    assert store.hash_input(Path("/tmp/x.txt"), opener=units[0]) is first


def test_the_openers_folder_listing_hashes_as_the_receipt_store_lists_on_the_host(tmp_path, openers):
    """A folder input's digest is the host listing's (`provenance.store._listing`) for a tree inside the
    reach: nested files, a link to a file and to a folder inside it, a broken link, a non-UTF-8 name."""
    root = tmp_path / "reach"
    tree = root / "tree"
    (tree / "sub" / "deep").mkdir(parents=True)
    (tree / "a.txt").write_text("a")
    (tree / "sub" / "b.bin").write_bytes(os.urandom(4096))
    (tree / "sub" / "deep" / "c.fits").write_bytes(b"\0" * 2880)
    (tree / os.fsdecode(b"name-\xff.txt")).write_text("odd")
    (tree / "to_a").symlink_to(tree / "a.txt")
    (tree / "to_sub").symlink_to(tree / "sub")
    (tree / "broken").symlink_to(tree / "absent")
    opener = openers(read=(root,), tmp=None)
    assert opener.listing(tree) == store_module._listing(tree)
    store = ReceiptStore(tmp_path / "receipts")
    entry = store.hash_input(tree, opener=opener)
    assert entry.basis == "listing" and entry.sha256 == store_module.sha256_bytes(store_module._listing(tree))


def test_a_toolkit_call_naming_tmp_receipts_the_units_own_file_under_its_tmp_spelling(tmp_path, openers):
    """[F29], the receipt half: a call naming /tmp/x hashes the unit's own /tmp/x and the receipt's
    input names /tmp/x, never the host's /tmp/x."""
    from auto_research.agents.react import SandboxToolProvider

    tool = "research_toolkit.tk.fit"
    unit_tmp, work = tmp_path / "unit_tmp", tmp_path / "w0"
    unit_tmp.mkdir()
    work.mkdir()
    name = f"ar-f29-{tmp_path.name}.csv"
    (unit_tmp / name).write_bytes(b"the unit's rows\n")
    host = Path("/tmp") / name
    host.write_bytes(b"someone else's file\n")
    try:
        store = ReceiptStore(tmp_path / "receipts")
        registry = FakeRegistry(known={tool}, mcp=set(), schema={"properties": {"csv_path": {"kind": "path"}}})
        provider = SandboxToolProvider(
            registry, FakeSandbox(tool_fn=lambda m, f, a: {"exit_code": 0, "stdout": "ok"}, commit=RECORDED_COMMIT),
            cwd=work, receipts=store, receipt_source="analyst_worker_0",
            opener=openers(read=(), write=(work,), tmp=unit_tmp, label="opener-f29"))
        out = asyncio.run(provider.execute(tool, {"csv_path": f"/tmp/{name}"}))
        assert not out.is_error, out.text
        (result,) = store.receipts(source="analyst_worker_0", kind="result")
        assert [(str(i.path), i.sha256) for i in result.inputs] == [
            (f"/tmp/{name}", hashlib.sha256(b"the unit's rows\n").hexdigest())]
    finally:
        host.unlink()


def test_a_minting_provider_without_an_opener_is_refused_at_construction(tmp_path):
    from auto_research.agents.react import SandboxToolProvider

    with pytest.raises(ValueError, match="opener"):
        SandboxToolProvider(FakeRegistry(known=set(), mcp=set()), FakeSandbox(), cwd=tmp_path,
                            receipts=ReceiptStore(tmp_path / "receipts"), receipt_source="analyst_worker_0")


@pytest.mark.slow
def test_an_input_the_opener_could_not_answer_marks_the_call_unverified(tmp_path, openers, monkeypatch):
    """An opener that fails mid-call (a hung mount, stood in for by stopping its process) leaves the
    input unhashed: named on the call and its receipts marked unverified, never silently dropped."""
    from auto_research.sandbox import opener as opener_module
    from auto_research.sandbox.persistent import _descendant_pids

    monkeypatch.setattr(opener_module, "OPENER_TIMEOUT_S", 2)
    (tmp_path / "rows.csv").write_text("x\n")
    opener = openers(read=(tmp_path,), tmp=None)
    assert opener.stat(tmp_path / "rows.csv").kind == "file"
    stopped = [opener._proc.pid, *_descendant_pids(opener._proc.pid)]
    for pid in stopped:
        os.kill(pid, signal.SIGSTOP)
    store = ReceiptStore(tmp_path / "receipts")
    try:
        state = inputs_before(store, {"csv_path": str(tmp_path / "rows.csv")}, opener=opener)
    finally:
        for pid in stopped:
            try:
                os.kill(pid, signal.SIGCONT)
            except ProcessLookupError:
                pass
    assert state.inputs == [] and len(state.unhashed) == 1 and "rows.csv" in state.unhashed[0]
    out = receipt_call(store, source="analyst_worker_0", produced_by="research_toolkit.tk.fit",
                       args={}, text="ok", failed=False, state=state, commit=RECORDED_COMMIT, opener=opener)
    assert "unverified" in out.result.flags
    assert any("could not be hashed" in note and "rows.csv" in note for note in out.notes)


@pytest.mark.slow
def test_an_opener_started_from_a_thread_that_ends_keeps_running(tmp_path, openers):
    """bwrap's --die-with-parent follows the spawning thread: every opener is spawned from one
    long-lived thread, so a start from a short-lived one (an executor's) leaves it running (F2)."""
    (tmp_path / "f").write_text("x")
    opener = openers(read=(tmp_path,), tmp=None)
    starter = threading.Thread(target=lambda: opener.stat(tmp_path / "f"))
    starter.start()
    starter.join()
    pid = opener._proc.pid
    time.sleep(1.0)
    assert opener.is_alive
    assert opener.stat(tmp_path / "f").kind == "file" and opener._proc.pid == pid

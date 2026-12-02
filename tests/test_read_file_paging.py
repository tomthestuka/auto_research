"""One paged read for every role (no LLM): the worker's read_file through its real provider, opened
by a real opener (a jailed process) over its reach, with a ``/tmp`` of its own (step 3)."""

import asyncio
import os

import pytest

from auto_research.agents.react import (
    _MAX_LINE_CHARS,
    _MAX_WINDOW_CHARS,
    SandboxToolProvider,
)
from auto_research.provenance import ReceiptStore
from auto_research.provenance.store import is_evidence
from tests.doubles import FakeRegistry
from tests.doubles import FakeSandbox


@pytest.fixture
def worker(tmp_path):
    from auto_research.sandbox.opener import Opener

    allowed = tmp_path / "allowed"
    (allowed / "w0").mkdir(parents=True)
    opener = Opener.for_unit(read=(allowed,), tmp=tmp_path / "unit_tmp", label="opener-test")
    store = ReceiptStore(tmp_path / "receipts")
    provider = SandboxToolProvider(FakeRegistry(known=set(), mcp=set()), FakeSandbox(), cwd=allowed / "w0",
                                   receipts=store, receipt_source="analyst_worker_0", opener=opener)
    yield provider, allowed, store
    opener.close()


def _read(provider, **args):
    return asyncio.run(provider.execute("read_file", args))


def test_a_worker_pages_a_long_file_to_its_last_line(worker):
    provider, allowed, store = worker
    (allowed / "w0" / "long.txt").write_text("".join(f"line {i}\n" for i in range(1, 2501)))
    seen, offset = [], 1
    while True:
        out = _read(provider, path="long.txt", offset=offset)  # relative: the worker's folder
        assert not out.is_error
        seen += [line for line in out.text.splitlines() if "\tline " in line]
        if "offset=" not in out.text:
            break
        offset = int(out.text.rsplit("offset=", 1)[1].split()[0])
    assert seen[-1].endswith("line 2500") and len(seen) == 2500
    receipt = store.receipts()[0]
    assert receipt.produced_by == "read_file" and not is_evidence(receipt)


def test_a_huge_line_is_cut_and_marked_and_a_read_stays_bounded(worker):
    provider, allowed, _ = worker
    (allowed / "w0" / "one.jsonl").write_text(("y" * 50_000_000) + "\n" + ("z" * 10) + "\n")
    out = _read(provider, path=str(allowed / "w0" / "one.jsonl"))
    assert len(out.text) <= _MAX_WINDOW_CHARS + 300
    assert f"… [+{50_000_000 - _MAX_LINE_CHARS:,} chars]" in out.text and "zzzzzzzzzz" in out.text


@pytest.mark.parametrize("args, first, error", [
    ({"offset": -5}, "1\ta", False), ({"offset": 10**9}, "3\tc", False), ({"limit": 0}, "1\ta", False),
    ({"offset": None}, "1\ta", False), ({"offset": "1, "}, "invalid argument", True),
    ({"offset": float("inf")}, "invalid argument", True), ({"limit": 1e400}, "invalid argument", True),
])
def test_odd_offsets_are_clamped_or_answered(worker, args, first, error):
    provider, allowed, _ = worker
    (allowed / "w0" / "f.txt").write_text("a\nb\nc\n")
    out = _read(provider, path="f.txt", **args)
    assert out.is_error is error and first in out.text, out.text
    if args == {"limit": 0}:
        assert "offset=2" in out.text  # one line, then the next offset


def test_a_worker_cannot_read_outside_its_reach(worker, tmp_path):
    provider, allowed, store = worker
    secret = tmp_path / "secret.txt"
    secret.write_text("key")
    os.symlink(secret, allowed / "w0" / "link.txt")
    # The secret sits under the host's /tmp, so in the unit's view (its own /tmp) it is absent; a link
    # out of the reach resolves to nothing there either. Never the secret's bytes.
    for path in (str(secret), "../../secret.txt", "link.txt"):
        out = _read(provider, path=path)
        assert out.is_error and "does not exist" in out.text and "key" not in out.text, (path, out.text)
    for path in ("/etc/passwd", ""):  # mounted for the interpreter or no path at all: refused
        out = _read(provider, path=path)
        assert out.is_error and "not permitted" in out.text, path
    assert not any("key" == store.text(r.handle) for r in store.receipts())


def test_a_file_named_like_a_governance_file_inside_the_reach_is_read(worker):
    # The repository's own files are in no unit's reach (preflight reach_excludes_repo); inside the
    # reach no name is refused (a toolkit's own CLAUDE.md is readable, ruling 2026-11-18).
    provider, allowed, _ = worker
    (allowed / "w0" / "CLAUDE.md").write_text("the toolkit's contract\n")
    out = _read(provider, path="CLAUDE.md")
    assert not out.is_error and "the toolkit's contract" in out.text, out.text


def test_a_file_with_no_newline_is_read_in_bounded_chunks(worker):
    provider, allowed, _ = worker
    (allowed / "w0" / "blob.txt").write_text("q" * 30_000_000)
    out = _read(provider, path="blob.txt")
    assert not out.is_error and f"… [+{30_000_000 - _MAX_LINE_CHARS:,} chars]" in out.text


def test_binary_files_and_fifos_are_answered_not_read(worker):
    provider, allowed, _ = worker
    (allowed / "w0" / "data.npy").write_bytes(b"\x93NUMPY\x00\x00" + bytes(5000))
    os.mkfifo(allowed / "w0" / "pipe")
    for path in ("data.npy", "pipe"):
        out = _read(provider, path=path)
        assert out.is_error and ("binary" in out.text or "regular file" in out.text), out.text


def test_a_worker_reads_its_own_tmp_where_its_shell_wrote_it(worker, tmp_path):
    # [F29] /tmp is the unit's own, as its shell and REPLs see it: the read finds the unit's file (the
    # receipt half, a call's input named /tmp/x, is tests/test_opener_receipts.py).
    provider, _, store = worker
    (tmp_path / "unit_tmp").mkdir(exist_ok=True)
    (tmp_path / "unit_tmp" / "anything.log").write_text("the unit's own tmp\n")
    out = _read(provider, path="/tmp/anything.log")
    assert not out.is_error and "the unit's own tmp" in out.text, out.text


def test_web_fetch_answers_a_malformed_offset():
    from auto_research.agents.react import execute_web_fetch

    class _Web:
        async def fetch(self, url, depth=None):
            return "a\nb\n"

    out = asyncio.run(execute_web_fetch(_Web(), {"url": "https://x.org", "offset": "2, "}))
    assert out.is_error and "invalid argument" in out.text


def test_past_the_count_ahead_cap_the_footer_says_more_lines_follow(worker, monkeypatch):
    import auto_research.agents.react as react

    provider, allowed, _ = worker
    monkeypatch.setattr(react, "_COUNT_AHEAD_CHARS", 50)
    (allowed / "w0" / "empty_lines.txt").write_text("x\n" + "\n" * 500)
    out = _read(provider, path="empty_lines.txt", limit=1)
    assert "more lines follow" in out.text and "offset=2" in out.text


def test_the_hosts_tmp_is_not_the_units_even_through_links(worker, tmp_path):
    from pathlib import Path

    provider, allowed, _ = worker
    outside = Path("/tmp") / f"ar-probe-{tmp_path.name}.log"
    outside.write_text("host tmp\n")
    try:
        (allowed / "w0" / "to_tmp.log").symlink_to(outside)
        for path in (str(outside), "to_tmp.log"):
            out = _read(provider, path=path)
            assert out.is_error and "host tmp" not in out.text, (path, out.text)
        out = _read(provider, path="/tmp")
        assert out.is_error and "folder" in out.text, out.text
    finally:
        outside.unlink()


def test_a_nul_in_a_read_only_roles_path_is_answered(tmp_path):
    from auto_research.agents.react import ReadOnlyToolProvider

    out = asyncio.run(ReadOnlyToolProvider(roots=[tmp_path]).execute("read_file", {"path": "/x\x00y"}))
    assert out.is_error and "not permitted" in out.text


def test_the_workers_listing_answers_the_same_reach_as_its_read(tmp_path):
    """The builtin list_dir runs in the worker's shell, but its target is asked of the worker's opener
    first: a path the reach does not answer is refused before anything runs (ruling 2026-11-22)."""
    from auto_research.sandbox.opener import Opener

    allowed = tmp_path / "allowed"
    (allowed / "w0").mkdir(parents=True)
    listed: list[str] = []
    sandbox = FakeSandbox(mcp_fn=lambda kind, args: listed.append(args["path"]) or
                           {"exit_code": 0, "stdout": "[]", "stderr": ""})
    registry = FakeRegistry(known={"mcp.builtin.list_dir"}, mcp={"mcp.builtin.list_dir"})
    opener = Opener.for_unit(read=(allowed,), tmp=tmp_path / "unit_tmp", label="opener-test")
    try:
        provider = SandboxToolProvider(registry, sandbox, cwd=allowed / "w0", opener=opener)
        from auto_research.units.reach import repo_root

        for path in ("/etc", str(repo_root()), "relative"):
            out = asyncio.run(provider.execute("mcp.builtin.list_dir", {"path": path}))
            assert out.is_error and "not permitted" in out.text, (path, out.text)
        for path in (str(allowed / "w0"), str(allowed / "missing")):  # a missing one: the shell says so
            assert not asyncio.run(provider.execute("mcp.builtin.list_dir", {"path": path})).is_error
        assert listed == [str(allowed / "w0"), str(allowed / "missing")]
        bare = SandboxToolProvider(registry, sandbox, cwd=allowed / "w0")  # no opener: nothing is listed
        assert asyncio.run(bare.execute("mcp.builtin.list_dir", {"path": str(allowed / "w0")})).is_error
    finally:
        opener.close()

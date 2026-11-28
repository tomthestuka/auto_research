"""The tool-boundary guard (Phase 3 step 1, B23): ``guard/inputs.py`` and ``guard/receipts.py``.

Every guarded tool's executor runs through one wrapper: the input validator before the call
(argument kinds, ``$ref`` resolved against the unit's own receipts, record pins, the call's own
products folder), then the call, then the runtime's receipts after it (inputs hashed, the store
bracket, the receipt with its producer, arguments, inputs, parents and flags). The providers keep
only execution. These tests hold:

- **parity**: for each role, driven through the freeze suite's seats (``tests/invariants/drivers.py``,
  built as ``run_research`` builds them, the worker's tools in the jailed REPL on the fixture toolkit),
  the receipts minted, the ledger's ``tool_call`` / ``tool_result`` lines, the calls the ledger
  rebuilds (``provenance.calls.ledger_calls``) and every tool result text equal the capture taken on
  the tree before B23 (``tests/fixtures/guard_tool_wrapper_parity.json``, ids, hashes and the run's
  folder replaced by stable placeholders); regenerate it only for a change that is meant:
  ``REGEN_GUARD_TOOL_WRAPPER_PARITY=1 pytest tests/test_guard_tool_wrapper.py -k regenerate``;
- the wrapper driven directly on plain harness tools and on a backend, with no provider code;
- its refusals: a call refused before it runs mints nothing.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from tests.invariants.drivers import (
    CLAIM,
    handles_shown,
    open_run,
    report_content,
    report_tools,
    run_chain,
    tool_named,
)
from tests.fixtures.toolkit import RECORDED_COMMIT

FIXTURE = Path(__file__).parent / "fixtures" / "guard_tool_wrapper_parity.json"
REGENERATE = "REGEN_GUARD_TOOL_WRAPPER_PARITY=1 pytest tests/test_guard_tool_wrapper.py -k regenerate"


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Model calls are traced to no service: the drivers' scripted provider is the only network."""
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


# ── the scenario: each role's tools, through its own turn ─────────────────────────────────────


def _worker_script(run: Any) -> list[Any]:
    """The worker's tools: toolkit calls of every argument kind (a path, an output folder, data by
    reference, a parameter with its reason, the environment chosen), the refusals the input
    validator and the call's preparation give, the shell, its folder listing, the in-process reads,
    the web, its environments; then its filing."""
    product = str(run.product)
    source = run.source("worker")
    workdir = run.workdir("worker")
    write, _, end = report_tools("worker")

    def own(sent: Any, n: int) -> str:
        return handles_shown(sent, source, "r")[n]

    def tk(suffix: str, **arguments: Any):
        return lambda sent: (tool_named(sent, suffix), arguments)

    def ref(n: int, pointer: str, **rest: Any):
        return lambda sent: (tool_named(sent, "plot_band_ratio"),
                             {"ratios": {"$ref": f"{own(sent, n)}#{pointer}"}, **rest})

    return [
        tk("band_pa_summary", csv_path=product),
        tk("write_band_table", csv_path=product, out_dir="anywhere"),
        ref(1, "/ratios", save_path="ratios.png", title="Band ratio per row"),
        lambda sent: (tool_named(sent, "plot_band_ratio"),
                      {"ratios": {"$ref": f"{source}:r999#/ratios"}}),
        lambda sent: (tool_named(sent, "plot_band_ratio"),
                      {"ratios": {"$ref": "analyst_worker_1:r1#/ratios"}}),
        tk("count_rows", csv_path=product, min_counts={"value": 900, "reason": "a chosen threshold"}),
        tk("count_rows", csv_path=product, min_counts=900),
        tk("count_rows", csv_path={"value": product, "reason": "a path"}, min_counts={"value": 1, "reason": "r"}),
        tk("band_pa_summary", csv_path=product, env="no-such-environment"),
        tk("band_pa_summary", csv_path=product, env=7),
        tk("band_pa_summary", csv_path=product, min_total_counts={"value": 1000, "reason": "keep bright rows"}),
        tk("count_lines", src={"store": "db", "bucket": "demo", "key": "absent/object.txt"}),
        tk("merge_tables", tables=["a.csv"], out_prefix="m"),
        lambda sent: (tool_named(sent, "bash_exec"), {"command": "ls"}),
        lambda sent: (tool_named(sent, "list_dir"), {"path": str(workdir)}),
        lambda sent: (tool_named(sent, "list_dir"), {"path": "/etc"}),
        ("read_file", {"path": product}),
        ("read_file", {"path": "/etc/passwd"}),
        ("read_file", {"path": "missing.txt"}),
        ("web_search", {"query": "band ratios"}),
        ("web_fetch", {"url": "https://example.org/a"}),
        ("list_env", {}),
        ("use_env", {"env": "no-such-environment"}),
        ("use_env", {}),
        (write, {"content": report_content("worker", claim=CLAIM) + "# figures\n- [self:1]\n"}),
        (end, {"summary": "filed"}),
    ]


def _paper(run: Any) -> Path:
    """The PDF the librarian's read downloaded into the papers folder."""
    from auto_research.env import papers_dir

    (pdf,) = sorted(papers_dir().glob("*.pdf"))
    return pdf


def _reviewer_script(run: Any) -> list[Any]:
    product = run.product
    return [
        ("read_file", {"path": str(product)}),
        ("read_file", {"path": "/etc/passwd"}),
        ("read_file", {"path": str(product.parent / "missing.txt")}),
        ("list_dir", {"path": str(product.parent)}),
        ("list_dir", {"path": str(product.parent / "missing")}),
        ("text_search", {"query": "band ratios"}),
        ("web_search", {"query": "band ratios"}),
        ("web_fetch", {"url": "https://example.org/r"}),
        ("web_fetch", {"url": ""}),
        lambda sent: ("read_paper", {"path": str(_paper(run))}),
        ("read_paper", {"path": str(product)}),
        *run.file_script("reviewer"),
    ]


def _librarian_script(run: Any) -> list[Any]:
    return [
        ("search_literature", {"source": "arxiv", "query": "band ratios"}),
        ("read_paper", {"hit": 1}),
        ("read_paper", {"hit": 1}),
        ("read_paper", {"hit": 7}),
        ("web_fetch", {"url": "https://example.org/l"}),
        lambda sent: ("web_fetch", {"handle": handles_shown(sent, "lib", "w")[0], "offset": 5}),
        ("web_fetch", {"handle": "lib:w99"}),
        ("text_search", {"query": "band ratios"}),
        lambda sent: ("read_paper", {"handle": handles_shown(sent, "lib", "p")[0]}),
        *run.file_script("librarian"),
    ]


def _lead_script(run: Any) -> list[Any]:
    product = run.product
    return [
        ("read_file", {"path": str(product)}),
        ("read_file", {"path": "/etc/passwd"}),
        ("list_dir", {"path": str(product.parent)}),
        ("web_search", {"query": "band ratios"}),
        ("web_fetch", {"url": "https://example.org/d"}),
        *run.file_script("lead"),
    ]


# ── the capture ───────────────────────────────────────────────────────────────────────────────

_HEX = re.compile(r"(?<![0-9a-f])(?:[0-9a-f]{64}|[0-9a-f]{40}|[0-9a-f]{32}|[0-9a-f]{12}|[0-9a-f]{10})(?![0-9a-f])")
#: The blob store's fan-out folder (a hash's first two characters).
_FANOUT = re.compile(r"/blobs/[0-9a-f]{2}/")
#: Keys left out: times, and a text's length (it follows the run folder's path; the text is compared).
_TIME_KEYS = {"ts", "created_at", "elapsed_s", "time", "t", "chars"}


class _Stable:
    """Replaces what differs between two runs of one scenario: the run's folder, ids, hashes and the
    toolkit's commits (each distinct value numbered by its first appearance, so equal values stay
    equal and distinct ones distinct)."""

    def __init__(self, root: Path) -> None:
        self.roots = sorted({str(root), str(root.resolve())}, key=len, reverse=True)
        self.seen: dict[str, str] = {}

    def text(self, value: str) -> str:
        for root in self.roots:
            value = value.replace(root, "<root>")
        value = _FANOUT.sub("/blobs/<fan>/", value)

        def number(match: re.Match) -> str:
            found = match.group(0)
            if found not in self.seen:
                self.seen[found] = f"<{len(found)}:{len(self.seen)}>"
            return self.seen[found]

        return _HEX.sub(number, value)

    def __call__(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.text(str(k)): self(v) for k, v in value.items() if k not in _TIME_KEYS}
        if isinstance(value, (list, tuple)):
            return [self(v) for v in value]
        return value


def _blob(store: Any, sha: str | None) -> str | None:
    if not sha:
        return None
    path = store.blob_path(sha)
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _receipt(store: Any, receipt: Any) -> dict:
    record = receipt.model_dump(mode="json")
    for key in ("created_at",):
        record.pop(key, None)
    # The bytes behind each hash, so a stable placeholder still pins what was hashed.
    record["args"] = _blob(store, receipt.args_sha256)
    record["returned"] = _blob(store, receipt.returned_sha256)
    if receipt.kind in ("result", "web", "commit"):
        record["data"] = Path(receipt.path).read_text(encoding="utf-8")
    return record


def _ledger(path: Path) -> list[dict]:
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event.get("event", "").rsplit(".", 1)[-1] in ("tool_call", "tool_result"):
            lines.append({k: event.get(k) for k in ("event", "actor", "level", "summary", "data")})
    return lines


def _dump(run: Any) -> dict:
    from auto_research.provenance.calls import ledger_calls

    stable = _Stable(run.root)
    store = run.receipts
    return stable({
        "receipts": [_receipt(store, r) for r in store.receipts()],
        "ledger": _ledger(run.ledger),
        "ledger_calls": [dataclasses.asdict(c) for c in ledger_calls(run.ledger)],
    })


async def _roles(tmp_path: Path) -> dict:
    async with open_run(tmp_path) as run:
        librarian = await run.turn("librarian", _librarian_script(run))
        reviewer = await run.turn("reviewer", _reviewer_script(run))
        worker = await run.turn("worker", _worker_script(run))
        lead = await run.turn("lead", _lead_script(run), handed=[worker])
        for turn in (reviewer, librarian, worker, lead):
            assert turn.filed, (turn.role, turn.error)
        return _dump(run)


async def _chain(tmp_path: Path) -> dict:
    chain = await run_chain(tmp_path)
    assert chain.lead.filed and chain.lead.commits(), chain.lead.error
    return _dump(chain.run)


def _assert_as_before(part: str, got: dict) -> None:
    golden = json.loads(FIXTURE.read_text())[part]
    for key in ("receipts", "ledger", "ledger_calls"):
        assert got[key] == golden[key], (part, key)


def test_each_role_mints_and_records_exactly_as_before(tmp_path):
    """Parity (B23's acceptance test): every receipt, ledger line, rebuilt call and tool result text
    of each role's tools equals the pre-B23 capture."""
    _assert_as_before("roles", asyncio.run(_roles(tmp_path)))


def test_a_commit_mints_and_records_exactly_as_before(tmp_path):
    """Parity of the coding pipeline's ``commit`` receipt: one approved link through the lead's turn."""
    _assert_as_before("chain", asyncio.run(_chain(tmp_path)))


@pytest.mark.skipif(not os.environ.get("REGEN_GUARD_TOOL_WRAPPER_PARITY"),
                    reason="writes the fixture; set REGEN_GUARD_TOOL_WRAPPER_PARITY=1 to regenerate it")
def test_regenerate_the_parity_fixture(tmp_path):
    """Rewrites ``tests/fixtures/guard_tool_wrapper_parity.json`` from what the scenario mints now."""
    (tmp_path / "roles").mkdir()
    (tmp_path / "chain").mkdir()
    got = {"roles": asyncio.run(_roles(tmp_path / "roles")), "chain": asyncio.run(_chain(tmp_path / "chain"))}
    FIXTURE.write_text(json.dumps({"_regenerate": REGENERATE, **got}, indent=1, ensure_ascii=False) + "\n")



# ── the wrapper on a tool set with no provider code ───────────────────────────────────────────


UNIT = "unit_a"


def _store(tmp_path: Path):
    from auto_research.provenance import ReceiptStore

    return ReceiptStore(tmp_path / "receipts")


def _plain_tools():
    """Plain harness tools under harness producer names, with no provider behind them: a read that
    answers, a search that fails, a listing that refuses before any work."""
    from auto_research.guard.receipts import NotRun
    from auto_research.harness.tools import Tool, ToolOutcome

    async def read(arguments):
        return ToolOutcome(text=f"found {arguments.get('path')}")

    async def broken(arguments):
        return ToolOutcome(text="search failed: no index", is_error=True)

    async def fenced(arguments):
        return NotRun(ToolOutcome(text="path not permitted", is_error=True))

    schema = {"type": "object", "properties": {"path": {"type": "string"}}}
    return {t.name: t for t in (Tool(name=n, description=n, input_schema=schema, execute=e)
                                for n, e in (("read_file", read), ("web_search", broken), ("list_dir", fenced)))}


def test_the_wrapper_receipts_plain_tools(tmp_path):
    """``guard_call`` over plain harness tools' executors: an answer is minted under the tool's name
    and labelled with its handle; an error is minted flagged failed where the rule says so; a refusal
    before any work, a tool with no rule and a unit with no store mint nothing."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import Mint, guard_call

    store = _store(tmp_path)
    scope = Scope(store=store, source=UNIT)
    tools = _plain_tools()

    async def go():
        run = lambda name, mint, unit=scope: guard_call(  # noqa: E731
            name, {"path": "a.txt"}, unit, tools[name].execute, mint)
        return (await run("read_file", Mint("result"), Scope()), await run("read_file", Mint("result")),
                await run("web_search", Mint("result", errors=True)), await run("list_dir", Mint("result")),
                await run("read_file", None))

    unminted, found, broken, fenced, unruled = asyncio.run(go())

    assert unminted.text == "found a.txt" and unminted.receipt_call_id is None
    first, second = store.receipts(source=UNIT)
    assert (first.produced_by, first.flags, second.produced_by, second.flags) == (
        "read_file", [], "web_search", ["failed"])
    assert found.text.startswith(f"[receipt {first.handle}]") and found.receipt_call_id == first.call_id
    assert broken.is_error and broken.text.startswith(f"[receipt {second.handle}]")
    assert (fenced.text, unruled.text) == ("path not permitted", "found a.txt")
    assert len(store.receipts()) == 2


def test_an_in_process_producer_is_a_listed_harness_name(tmp_path):
    """``mint_result`` refuses to mint under a name ``provenance.store.HARNESS_PRODUCERS`` does not
    list: a wiring fault of our own code, raised, never a receipt."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import mint_result
    from auto_research.harness.tools import ToolOutcome

    store = _store(tmp_path)
    with pytest.raises(ValueError, match="not a harness producer"):
        mint_result(Scope(store=store, source=UNIT), "lookup", {}, ToolOutcome(text="x"))
    assert store.receipts() == []


class _Backend:
    """An execution backend with no provider code: a toolkit tool whose manifest declares a path, a
    parameter, data and an output folder; ``run`` returns what the tool would return."""

    MANIFEST = {"type": "object", "properties": {
        "csv_path": {"kind": "path", "type": "string"},
        "ratios": {"kind": "data", "type": "array"},
        "threshold": {"kind": "parameter", "type": "number", "default": 1.0},
        "out_dir": {"kind": "output", "shape": "folder", "type": "string"},
        "src": {"kind": "record", "type": "object"},
    }}

    def __init__(self, *, route_error: str | None = None, fence: bool = False, writes: tuple = (),
                 untested: bool = False, returns: Any = None, manifest: dict | None = None) -> None:
        self.calls: list = []
        self.route_error, self.fence, self.writes, self.untested = route_error, fence, writes, untested
        self.returns, self.manifest = returns, manifest or self.MANIFEST

    def tool_entry(self, name):
        from auto_research.guard.inputs import ToolEntry

        if name == "absent":
            return ToolEntry(producer="research_toolkit.pkg.absent", known=False)
        return ToolEntry(producer=f"research_toolkit.pkg.{name}", schema=self.manifest, module="pkg.lib",
                         fn=name, writes=self.writes, returns=self.returns)

    def refused(self, entry, arguments):
        from auto_research.harness.tools import ToolOutcome

        return ToolOutcome(text="outside the reach", is_error=True) if self.fence else None

    async def shell_environment(self):
        return None, None

    async def route(self, entry, args):
        return ("elsewhere" if self.untested else None), self.route_error, self.untested

    async def run(self, call):
        self.calls.append(call)
        if "out_dir" not in call.sent:  # a manifest without the output folder: a listing, no products
            return {"exit_code": 0, "stdout": "made", "ratios": [0.25, 0.5]}
        table = Path(call.sent["out_dir"]) / "table.csv"
        table.write_text("a,b\n1,2\n", encoding="utf-8")
        return {"exit_code": 0, "stdout": "made", "ratios": [0.25, 0.5],
                "products": [{"path": str(table), "caption": "The table"}]}

    async def stamps(self, entry, ran):
        from auto_research.guard.receipts import Stamps

        return Stamps(env="e" * 64 if self.untested else None, env_default=True, commit=RECORDED_COMMIT,
                      environment="ar-other" if self.untested else None)

    def finish(self, call, raw, figures, exit_code, elapsed):
        from auto_research.guard.receipts import Finish

        return Finish(prefix="", suffix="", result=None)


def test_the_wrapper_guards_a_backends_call_and_mints_it(tmp_path):
    """``guard_toolkit_call`` over a backend: the output folder is the call's own, a default is passed
    and recorded, the input file is hashed, the product minted, the context and call id ride the
    outcome; a reference to the unit's own result resolves to its value and becomes the parent."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_toolkit_call

    csv = tmp_path / "rows.csv"
    csv.write_text("x\n1\n", encoding="utf-8")
    cwd = tmp_path / UNIT
    cwd.mkdir()
    store = _store(tmp_path)
    backend = _Backend()
    # The input is hashed through the unit's opener (step 3): a real one reading the test's folder.
    from tests.fixtures.reach import close_openers, opener_for

    scope = Scope(store=store, source=UNIT, cwd=cwd, opener=opener_for(tmp_path))

    async def go():
        first = await guard_toolkit_call(backend, "make", {"csv_path": str(csv), "out_dir": "x"}, scope)
        handle = store.receipts(source=UNIT, kind="result")[0].handle
        second = await guard_toolkit_call(
            backend, "make", {"csv_path": str(csv), "out_dir": "x", "ratios": {"$ref": f"{handle}#/ratios"}}, scope)
        return first, second, handle

    try:
        first, second, handle = asyncio.run(go())
    finally:
        close_openers()

    call = backend.calls[0]
    folder = cwd / "products" / "make" / call.call_id
    assert call.sent["out_dir"] == str(folder) and call.sent["threshold"] == 1.0
    assert first.call_context["products_dir"] == str(folder) and first.call_context["defaults"] == {"threshold": 1.0}
    result = store.get(handle)
    assert first.receipt_call_id == call.call_id == result.call_id
    assert result.produced_by == "research_toolkit.pkg.make" and [str(i.path) for i in result.inputs] == [str(csv)]
    assert backend.calls[1].sent["ratios"] == [0.25, 0.5]
    later = store.receipts(source=UNIT, kind="result")[1]
    assert later.parents == [handle] and f"[receipt {later.handle}]" in second.text


@pytest.mark.parametrize("case", ["peer_ref", "reason_on_path", "route", "reach"])
def test_a_call_the_wrapper_refuses_runs_nothing_and_mints_nothing(tmp_path, case):
    """Each refusal before the run: a reference to another unit's result, a reason on a path, the
    backend's own routing refusal, a reach refusal. The tool never runs and the store stays empty
    of this unit's receipts."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_toolkit_call

    store = _store(tmp_path)
    peer = store.mint(source="unit_b", kind="result", produced_by="research_toolkit.pkg.make", toolkit_commit=RECORDED_COMMIT, data="{}")
    cwd = tmp_path / UNIT
    cwd.mkdir()
    backend = _Backend(route_error="Environment e is not available here." if case == "route" else None,
                       fence=case == "reach")
    arguments = {"csv_path": "rows.csv", "out_dir": "x"}
    if case == "peer_ref":
        arguments["ratios"] = {"$ref": f"{peer.handle}#/ratios"}
    if case == "reason_on_path":
        arguments["csv_path"] = {"value": "rows.csv", "reason": "chosen"}
    out = asyncio.run(guard_toolkit_call(backend, "make", arguments, Scope(store=store, source=UNIT, cwd=cwd)))

    assert out.is_error and out.receipt_call_id is None
    assert backend.calls == [] and store.receipts(source=UNIT) == []
    assert {"peer_ref": "passes on its own agent's results", "reason_on_path": "takes no reason", "route": "is not available",
            "reach": "outside the reach"}[case] in out.text


def test_a_commit_is_minted_only_when_the_session_committed(tmp_path):
    """``guard_commit``: a submission that moved the session's commit mints one ``commit`` receipt from
    the session's state; one that did not, or with no session open, mints nothing."""
    from types import SimpleNamespace

    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_commit
    from auto_research.harness.tools import ToolOutcome

    store = _store(tmp_path)
    scope = Scope(store=store, source=UNIT)
    session = SimpleNamespace(last_commit_sha=None, branch="ai", submits_used=1, submit_cap=3,
                              tool_spec=SimpleNamespace(proposed_tool_name="t"))

    async def commit():
        session.last_commit_sha = "ab" * 20
        return ToolOutcome(text="committed")

    async def reject():
        return ToolOutcome(text="rejected")

    async def go():
        return (await guard_commit(scope, session, commit), await guard_commit(scope, session, reject),
                await guard_commit(scope, None, reject))

    committed, rejected, unopened = asyncio.run(go())
    (receipt,) = store.receipts(kind="commit")
    assert committed.text.startswith(f"[receipt {receipt.handle}] (commit)") and receipt.produced_by == "approve_edit"
    assert (rejected.text, unopened.text) == ("rejected", "rejected")



class _IO:
    """What a store bracket records of one call (``store.records.CallIO``): nothing read or written."""

    reads: list = []
    writes: list = []
    flags: list = []
    carried: list = []
    notes: list = []
    window = None

    def summary(self) -> str:
        return ""


class _Records:
    """The unit's view of a store's records (``store.records.StoreRecords``), faked: its bracket
    records what it was handed; no store folder is a path a call may name."""

    stores: dict = {}

    def __init__(self) -> None:
        self.brackets: list = []

    def bracket(self, declared, given):
        import contextlib

        self.brackets.append((tuple(declared), [dict(g) for g in given]))

        @contextlib.asynccontextmanager
        async def window():
            yield _IO()

        return window()

    def stamp_flags(self, *args):
        return []


def test_the_bracket_is_handed_the_pinned_records_and_the_declared_stores(tmp_path):
    """A record written without its version is pinned before the call (``record_versions``); the
    store bracket around the call is handed the pinned record (``given``) and the stores the manifest
    names in ``writes`` (``declared``); the call's arguments record the pinned version."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_toolkit_call

    cwd = tmp_path / UNIT
    cwd.mkdir()
    records = _Records()
    backend = _Backend(writes=("db",))
    scope = Scope(store=_store(tmp_path), source=UNIT, cwd=cwd, records=records,
                  record_versions=lambda store, bucket, key: "v7")
    out = asyncio.run(guard_toolkit_call(
        backend, "make", {"src": {"store": "db", "bucket": "b", "key": "k"}, "out_dir": "x"}, scope))

    assert not out.is_error, out.text
    pinned = {"store": "db", "bucket": "b", "key": "k", "version_id": "v7"}
    assert records.brackets == [(("db",), [pinned])]
    assert backend.calls[0].args["src"] == pinned and out.call_context["records"] == {"src": pinned}


def test_an_environment_override_runs_and_is_marked_untested(tmp_path):
    """The backend's routing ran the call in another environment than the tool's tested one: the
    call runs there, its receipt carries the untested flag and the fingerprint, and the result names
    the environment."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_toolkit_call

    cwd = tmp_path / UNIT
    cwd.mkdir()
    store = _store(tmp_path)
    backend = _Backend(untested=True)
    out = asyncio.run(guard_toolkit_call(backend, "make", {"out_dir": "x", "env": "ar-other"},
                                         Scope(store=store, source=UNIT, cwd=cwd)))

    (result,) = store.receipts(source=UNIT, kind="result")
    assert backend.calls[0].route == "elsewhere" and "env" not in backend.calls[0].sent
    assert result.env_untested and result.env == "e" * 64
    assert "[ran in ar-other @ env:eeeeeeeeeeee, untested environment for this tool]" in out.text


def test_a_tool_the_backend_does_not_know_is_no_such_tool(tmp_path):
    """A name the backend does not know gets the harness's own answer, word for word, runs nothing
    and mints nothing (§9.3.9)."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_toolkit_call
    from auto_research.harness.loop import NO_SUCH_TOOL, ToolRun, harness_answer
    from auto_research.models import ToolCall

    store = _store(tmp_path)
    backend = _Backend()
    out = asyncio.run(guard_toolkit_call(backend, "absent", {}, Scope(store=store, source=UNIT, cwd=tmp_path)))

    harness = harness_answer(ToolRun(call=ToolCall(id="c1", name="absent", arguments={}), tool=None,
                                     arguments={}))
    assert out.is_error and NO_SUCH_TOOL in out.text and out.text == harness.text
    assert backend.calls == [] and store.receipts() == [] and out.receipt_call_id is None


def test_the_guard_loads_neither_the_loop_nor_a_provider(tmp_path):
    """``guard.inputs`` and ``guard.receipts`` import no ``harness.loop``, no ``models.providers`` and
    no ``agents`` module (step 3 runs them in an MCP tool handler). Measured in a fresh interpreter
    with the package's own ``__init__`` (which loads the graph lazily) set aside."""
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1] / "src" / "auto_research"
    probe = (
        "import importlib, sys, types\n"
        f"pkg = types.ModuleType('auto_research'); pkg.__path__ = [{str(root)!r}]\n"
        "sys.modules['auto_research'] = pkg\n"
        "importlib.import_module('auto_research.guard.inputs')\n"
        "importlib.import_module('auto_research.guard.receipts')\n"
        "print(' '.join(m for m in sys.modules if m.startswith('auto_research.')))\n"
    )
    loaded = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True,
                            check=True).stdout.split()
    assert "auto_research.guard.receipts" in loaded
    assert [m for m in loaded if m.startswith(("auto_research.harness.loop", "auto_research.models",
                                               "auto_research.agents"))] == []


# ── roles on receipts (value boxes, row 3) ──────────────────────────────────────────────────────


#: The backend's manifest plus a setting with a declared default (``mode``), which the runtime now
#: fills, runs with and records as it does a parameter's.
_WITH_SETTING = {"type": "object", "properties": {
    **_Backend.MANIFEST["properties"], "mode": {"kind": "setting", "type": "string", "default": "fast"}}}

#: Every role a ``returns`` mapping records, wildcard and text outputs included.
#: The backend's manifest without its output folder: what a listing tool may take (it writes no products).
_NO_OUTPUT = {"type": "object", "properties": {k: v for k, v in _Backend.MANIFEST["properties"].items() if k != "out_dir"}}

_ROLES = {"$stdout": "measured", "$products": "log", "/ratios": "measured", "/*/store": "constant",
          "/threshold": {"role": "echo", "of": "threshold"}, "/band": {"role": "echo", "of": ["threshold", "mode"]}}


def test_a_toolkit_call_records_its_roles_and_its_defaulted_arguments_on_every_receipt(tmp_path):
    """``guard_toolkit_call``: every receipt the call mints (its result and its product) records the
    manifest's ``returns`` flattened and the arguments the manifest's default filled (the parameter
    and the setting the model left out, never the one it typed); a setting's declared default is
    sent and recorded in the call's context like a parameter's; the result's header names the roles
    on a line of its own."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_toolkit_call

    cwd = tmp_path / UNIT
    cwd.mkdir()
    store = _store(tmp_path)
    backend = _Backend(returns=_ROLES, manifest=_WITH_SETTING)
    from tests.fixtures.reach import close_openers, opener_for

    scope = Scope(store=store, source=UNIT, cwd=cwd, opener=opener_for(tmp_path))

    async def go():
        left_out = await guard_toolkit_call(backend, "make", {"out_dir": "x"}, scope)
        typed = await guard_toolkit_call(backend, "make", {"out_dir": "x", "mode": "slow",
                                                           "threshold": {"value": 2.0, "reason": "r"}}, scope)
        return left_out, typed

    try:
        left_out, typed = asyncio.run(go())
    finally:
        close_openers()

    assert not left_out.is_error and not typed.is_error, (left_out.text, typed.text)
    assert backend.calls[0].sent["mode"] == "fast" and backend.calls[0].sent["threshold"] == 1.0
    assert left_out.call_context["defaults"] == {"threshold": 1.0, "mode": "fast"}
    flat = {"$stdout": "measured", "$products": "log", "/ratios": "measured", "/*/store": "constant",
            "/threshold": "echo:threshold", "/band": "echo:threshold,mode"}
    first = [r for r in store.receipts(source=UNIT) if r.call_id == backend.calls[0].call_id]
    second = [r for r in store.receipts(source=UNIT) if r.call_id == backend.calls[1].call_id]
    assert sorted(r.kind for r in first) == ["data", "result"] == sorted(r.kind for r in second)
    assert all(r.returns == flat and r.defaulted == ["threshold", "mode"] for r in first)
    assert all(r.returns == flat and r.defaulted == [] for r in second)
    header = left_out.text.splitlines()[1]
    assert header == ("[roles: $stdout measured · $products log · /ratios measured · /*/store constant · "
                      "/threshold echo of threshold · /band echo of threshold, mode]")
    # The receipt store replays what it recorded (a resume reads the roles back unchanged).
    from auto_research.provenance import ReceiptStore

    replayed = ReceiptStore(tmp_path / "receipts").get(first[0].handle)
    assert (replayed.returns, replayed.defaulted) == (flat, ["threshold", "mode"])


@pytest.mark.parametrize("returns, line", [
    (None, "[roles: none declared]"),
    ("navigation", "[roles: navigation]"),
])
def test_an_undeclared_tool_and_a_listing_say_so_on_the_roles_line(tmp_path, returns, line):
    """A tool declaring no ``returns`` records ``{}`` and says "none declared"; a listing tool records
    ``{"": "navigation"}``."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_toolkit_call

    from tests.fixtures.reach import close_openers, opener_for

    cwd = tmp_path / UNIT
    cwd.mkdir()
    store = _store(tmp_path)
    listing = returns == "navigation"
    try:
        out = asyncio.run(guard_toolkit_call(
            _Backend(returns=returns, manifest=_NO_OUTPUT if listing else None), "make",
            {} if listing else {"out_dir": "x"},
            Scope(store=store, source=UNIT, cwd=cwd, opener=opener_for(tmp_path))))
    finally:
        close_openers()
    assert out.text.splitlines()[1] == line
    recorded = {"": "navigation"} if listing else {}
    assert [r.returns for r in store.receipts(source=UNIT)] == [recorded] * (1 if listing else 2)


def test_a_tool_whose_returns_cannot_be_recorded_never_runs(tmp_path):
    """A ``returns`` the static check refuses (here an echo of an argument the tool does not take)
    refuses the call before it runs, as an argument with no kind does: nothing runs, nothing is minted."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import guard_toolkit_call

    cwd = tmp_path / UNIT
    cwd.mkdir()
    store = _store(tmp_path)
    backend = _Backend(returns={"/x": {"role": "echo", "of": "nope"}})
    out = asyncio.run(guard_toolkit_call(backend, "make", {"out_dir": "x"}, Scope(store=store, source=UNIT, cwd=cwd)))
    assert out.is_error and "This tool cannot run" in out.text and "nope" in out.text and "tool_request" in out.text
    assert backend.calls == [] and store.receipts() == []


def test_a_shell_call_records_no_roles_and_no_roles_line(tmp_path):
    """The builtin shell has no manifest: its receipt records no roles and its text gains no line."""
    from auto_research.guard.inputs import Scope, ToolEntry
    from auto_research.guard.receipts import guard_toolkit_call

    class Shell(_Backend):
        def tool_entry(self, name):
            return ToolEntry(producer="mcp.builtin.bash_exec", mcp=True)

        async def run(self, call):
            self.calls.append(call)
            return {"exit_code": 0, "stdout": "ok"}

    store = _store(tmp_path)
    out = asyncio.run(guard_toolkit_call(Shell(), "bash_exec", {"command": "true"},
                                         Scope(store=store, source=UNIT, cwd=tmp_path)))
    (receipt,) = store.receipts(source=UNIT)
    assert (receipt.returns, receipt.defaulted) == ({}, [])
    assert "[roles:" not in out.text


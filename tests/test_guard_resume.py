"""The door's own replay at a resume (Phase 3 step 5, row R2b; design R1 §1, the door's row).

The run's ledger is its checkpoint (CLAUDE.md §9.7 Resume). The door owns two things a resumed turn
needs, each replayed from the ledger rows alone:

- **open calls**: a call the model made in its turn's last batch with no result on the ledger is
  answered as interrupted (it ran) or not started, through the same ``tool_result`` line a live
  result takes, so the conversation rebuilt from the ledger and the ledger agree; a tool whose
  effect the ledger shows answers with what was done (the report tools: the change was saved);
- **report drafts**: every accepted write to a report of the turn is a create-once version file
  committed by its ``report.saved`` line; the latest version per target is restored, and a turn
  whose ``turn_end`` was accepted reads as filed (its reports locked).

The turns are production's (``tests.invariants.drivers``: the worker seat as ``run_research`` wires
it, its model scripted); a crash is the ledger cut where a process kill would leave it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from tests.invariants.drivers import CLAIM, open_run, report_content, report_tools


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


EDITED = "The band ratios are tabulated for each row of the product."


def _script() -> list[Any]:
    """Write the report (version 1), edit it (version 2), a batch of two calls, then file."""
    write, edit, end = report_tools("worker")
    return [
        (write, {"content": report_content("worker", claim=CLAIM)}),
        (edit, {"old_string": f"# summary\n{CLAIM}", "new_string": f"# summary\n{EDITED}"}),
        [("web_search", {"query": "band ratios"}), ("list_env", {})],
        (end, {"summary": "filed"}),
    ]


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines(keepends=True)


def _rows(lines: list[str]) -> list[dict]:
    return [json.loads(line) for line in lines]


def _index(rows: list[dict], unit: str, suffix: str, **data: Any) -> int:
    """The index of the first row of ``unit`` whose event ends with ``suffix`` and whose data holds
    ``data``."""
    for i, row in enumerate(rows):
        if row.get("actor") == unit and row["event"].endswith(suffix) and all(
                row["data"].get(k) == v for k, v in data.items()):
            return i
    raise LookupError((unit, suffix, data))


class _Crashed:
    """A worker turn run through production, filed, and its ledger as a crash would have left it."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path

    async def __aenter__(self) -> "_Crashed":
        self._run = open_run(self.tmp_path)
        self.run = await self._run.__aenter__()
        self.turn = await self.run.turn("worker", _script())
        assert self.turn.filed, self.turn.error
        self.unit = self.turn.unit
        self.worker = self.run.seats["worker"]
        self.lines = _lines(self.run.ledger)
        self.rows = _rows(self.lines)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self._run.__aexit__(*exc)

    def provider(self) -> Any:
        """The worker's report surface as its next turn of the same round builds it (production's
        ``execution_source`` over ``_make_report_workspace``): the same record, nothing written."""
        workspace = self.worker._make_report_workspace(())
        assert workspace.report_path == self.run.report_file("worker")
        return self.worker.execution_source(figure_sink=[], report_workspace=workspace)

    def cut(self, index: int, name: str = "cut") -> tuple[list[dict], Path]:
        """The ledger as a kill right after row ``index`` leaves it, as a file of its own."""
        path = self.tmp_path / f"{name}.jsonl"
        path.write_text("".join(self.lines[: index + 1]), encoding="utf-8")
        return self.rows[: index + 1], path

    async def answer(self, path: Path, calls: list[Any], rows: list[dict]) -> list[Any]:
        """Answer ``calls`` on the cut ledger ``path`` through the worker's own host (a monitor
        continuing that ledger, as a resumed run's does), then close the batch as the harness does."""
        from auto_research.agents.loop_hooks import RoleHost
        from auto_research.guard.server import record_interrupted
        from auto_research.monitor.events import RunMonitor

        monitor = RunMonitor(run_id=self.run.run_id, jsonl_path=path)
        kept, self.worker.monitor = self.worker.monitor, monitor
        try:
            host = RoleHost(self.worker, calls[0].action, calls[0].turn)
            outcomes = [await record_interrupted(host, call, rows) for call in calls]
            await host.record("tools", level=7, summary="the batch closed",
                              data=host.part("results_end"))
        finally:
            self.worker.monitor = kept
        return outcomes


# ── report versions ──────────────────────────────────────────────────────────────────────────


def test_each_accepted_write_is_a_create_once_version_committed_by_its_ledger_line(tmp_path):
    """Every accepted write saves a new version file beside the record (the record stays the
    current copy); its ``report.saved`` line names turn, target, version, hash and file, after the
    file and before the call's result; an unchanged report (``turn_end``) saves nothing new."""
    async def go() -> None:
        async with _Crashed(tmp_path) as crashed:
            rows, unit = crashed.rows, crashed.unit
            saved = [r for r in rows if r.get("actor") == unit and r["event"].endswith(".report.saved")]
            assert [(r["data"]["target"], r["data"]["version"]) for r in saved] == [("result", 1), ("result", 2)]
            (turn_id,) = {r["data"]["turn"] for r in saved}
            assert turn_id == next(r["data"]["turn"] for r in rows if r["event"].endswith(".turn_start")
                                   and r.get("actor") == unit)
            for line in saved:
                file = Path(line["data"]["file"])
                assert file.name.endswith(f".v{line['data']['version']}.json")
                assert hashlib.sha256(file.read_bytes()).hexdigest() == line["data"]["sha256"]
            # The commit point sits between the write and the write's result line.
            for tool, line in zip(("write_report", "edit_report"), saved):
                result = _index(rows, unit, ".tool_result", tool=tool)
                assert rows.index(line) < result
            latest = json.loads(Path(saved[-1]["data"]["file"]).read_text())
            assert latest["summary"] == EDITED
            record = crashed.run.report_file("worker")
            assert json.loads(record.read_text()) == latest  # the current copy every reader opens

    asyncio.run(go())


def test_a_version_is_created_once_and_a_changed_file_is_refused(tmp_path):
    """A version file already present (a crash between the file and its line) is never written
    over: the next save takes the number after it; a version whose file no longer holds what was
    saved refuses to load."""
    from auto_research.guard.report import SavedVersion, save_versions
    from auto_research.guard.turn import TurnState

    async def go() -> None:
        async with _Crashed(tmp_path) as crashed:
            provider = crashed.provider()
            provider.report_workspace.written_report = crashed.turn.report
            base = provider.report_workspace.report_path.with_suffix("")
            planted = base.with_name(f"{base.name}.v3.json")
            planted.write_text("a version saved without its line\n")
            turn = TurnState()
            save_versions(provider, turn)
            (entry,) = turn.saved
            assert entry["version"] == 4 and planted.read_text() == "a version saved without its line\n"
            save_versions(provider, turn)
            assert len(turn.saved) == 1  # unchanged: nothing saved again
            Path(entry["file"]).write_text("{}\n")
            with pytest.raises(ValueError, match="no longer holds"):
                SavedVersion("result", 4, entry["sha256"], entry["file"]).load()

    asyncio.run(go())


def test_drafts_restore_the_latest_version_and_a_filed_turn_reads_as_filed(tmp_path):
    """From the rows alone: cut before ``turn_end``, the turn is unfinished and its draft is the
    edited version, put back on the unit's report workspace (the record rewritten to it, unlocked);
    over the whole ledger the turn is filed and restoring locks its reports."""
    from auto_research.guard.report import report_drafts, restore_reports
    from auto_research.guard.turn import TurnState

    async def go() -> None:
        async with _Crashed(tmp_path) as crashed:
            rows, unit = crashed.rows, crashed.unit
            end = _index(rows, unit, ".tool_call", tool="turn_end")
            cut, _ = crashed.cut(end)
            ((key, unfinished),) = report_drafts(cut).items()
            assert key[0] == unit and not unfinished.filed
            assert unfinished.versions["result"].version == 2
            filed = report_drafts(rows)[key]
            assert filed.filed and filed.versions["result"].version == 2

            provider = crashed.provider()
            workspace = provider.report_workspace
            assert workspace.written_report is None and not workspace.locked
            workspace.report_path.write_text("{}\n")
            turn = TurnState()
            assert restore_reports(provider, unfinished, turn) == ["result"]
            assert workspace.written_report.summary == EDITED and not workspace.locked
            assert json.loads(workspace.report_path.read_text())["summary"] == EDITED
            from auto_research.guard.report import save_versions

            save_versions(provider, turn)
            assert turn.saved == []  # the restored version is known: nothing saved again
            restore_reports(provider, filed)
            assert workspace.locked

    asyncio.run(go())


# ── open calls ───────────────────────────────────────────────────────────────────────────────


def test_a_batch_cut_mid_call_is_answered_as_interrupted_and_the_rebuilt_turn_agrees(tmp_path):
    """Cut while the batch's first call ran: it is answered as interrupted, the call after it as not
    started, each through a ``tool_result`` line marked ``interrupted``; the conversation rebuilt
    from the ledger closes the batch with exactly those answers, and a second replay finds no open
    call."""
    from auto_research.agents.history import ledger_events, rebuild
    from auto_research.guard.server import open_calls
    from auto_research.models import ToolResultMessage
    from auto_research.monitor.events import read_rows

    async def go() -> None:
        async with _Crashed(tmp_path) as crashed:
            rows, unit = crashed.rows, crashed.unit
            cut, path = crashed.cut(_index(rows, unit, ".tool_call", tool="web_search"))
            ((key, calls),) = open_calls(cut).items()
            assert key[0] == unit
            assert [(c.tool, c.started) for c in calls] == [("web_search", True), ("list_env", False)]
            start = rows[_index(rows, unit, ".turn_start")]
            assert start["event"].endswith(f".{calls[0].action}.turn_start")  # the host's action
            stopped = calls[0].stopped_at
            outcomes = await crashed.answer(path, calls, cut)
            assert outcomes[0].is_error and outcomes[0].text == (
                f"web_search was interrupted when the run stopped at {stopped}; its result was not "
                "recorded. Call it again if you still need it.")
            assert outcomes[1].text == (
                f"list_env was not run: the run stopped at {stopped} before it started. Call it "
                "again if you still need it.")

            after = list(read_rows(path))
            lines = [r for r in after[len(cut):] if r["event"].endswith(".tool_result")]
            assert [(r["data"]["tool"], r["data"]["interrupted"], r["data"]["text"]) for r in lines] == [
                (c.tool, True, o.text) for c, o in zip(calls, outcomes)]
            turn = rebuild(ledger_events(path, unit))[key[1]]
            last = turn.messages[-1]
            assert isinstance(last, ToolResultMessage)
            assert [(p.tool_call_id, p.content, p.is_error) for p in last.results[-2:]] == [
                (c.call_id, o.text, True) for c, o in zip(calls, outcomes)]
            assert open_calls(after) == {}

    asyncio.run(go())


def test_a_write_interrupted_after_its_version_was_saved_says_so(tmp_path):
    """A report tool answers its interrupted call with what was done: cut after the edit's
    ``report.saved`` line, the edit is answered as saved, naming the version the draft restores to;
    cut before it, the plain answer."""
    from auto_research.guard.server import interrupted_outcome, open_calls

    async def go() -> None:
        async with _Crashed(tmp_path) as crashed:
            rows, unit = crashed.rows, crashed.unit
            saved = _index(rows, unit, ".report.saved", version=2)
            cut, _ = crashed.cut(saved)
            ((_, (call,)),) = open_calls(cut).items()
            assert call.tool == "edit_report" and call.started
            assert interrupted_outcome(call, cut).text == (
                f"edit_report was interrupted when the run stopped at {call.stopped_at}, after its "
                "change was saved: result is version 2, and your draft on file reads as that version. "
                "Continue from it.")
            before, _ = crashed.cut(saved - 1, "before")
            ((_, (call,)),) = open_calls(before).items()
            assert "its result was not recorded" in interrupted_outcome(call, before).text

    asyncio.run(go())


def test_a_tool_registers_its_own_interrupted_answer(monkeypatch):
    """The seam a tool's owner fills (the spawn tool: the child is up, or no child was created):
    its answer reads the call and the rows; ``None`` keeps the plain answer."""
    from auto_research.guard.server import (
        INTERRUPTED_ANSWERS, OpenCall, answer_interrupted, interrupted_outcome,
    )

    from auto_research.guard import server

    monkeypatch.setattr(server, "INTERRUPTED_ANSWERS", dict(INTERRUPTED_ANSWERS))  # left as it was

    call = OpenCall(instance="lead", turn="lead#1", action="cycle", tool="probe", call_id="c1",
                    arguments={"x": 1}, started=True, sequence=4, iteration=2,
                    stopped_at="2026-11-23 10:00:00 UTC")
    rows = [{"event": "probe.done", "data": {"call": "c1"}}]
    answer_interrupted("probe", lambda c, r: f"{c.tool} finished: {len(r)} row(s)" if r else None)
    assert server.INTERRUPTED_ANSWERS["probe"]
    assert interrupted_outcome(call, rows).text == "probe finished: 1 row(s)"
    assert interrupted_outcome(call, []).text.startswith("probe was interrupted when the run stopped at "
                                                         "2026-11-23 10:00:00 UTC")


def test_an_accepted_turn_end_is_committed_by_its_own_line_and_answered_as_accepted(tmp_path):
    """The acceptance is its own commit point: the door writes ``turn.accepted`` after the
    acceptance's effects and before the call's result. Cut between the two, the turn reads as filed
    and its ``turn_end`` is answered as accepted (not an error, nothing to file again); cut before
    the acceptance line, it is unfiled and answered as interrupted."""
    from auto_research.guard.report import report_drafts
    from auto_research.guard.server import interrupted_outcome, open_calls

    async def go() -> None:
        async with _Crashed(tmp_path) as crashed:
            rows, unit = crashed.rows, crashed.unit
            accepted = _index(rows, unit, ".turn.accepted")
            end_call = _index(rows, unit, ".tool_call", tool="turn_end")
            assert end_call < accepted < _index(rows, unit, ".tool_result", tool="turn_end")
            assert rows[accepted]["data"]["call"] == rows[end_call]["data"]["tool_call_id"]
            cut, _ = crashed.cut(accepted)
            ((key, reports),) = report_drafts(cut).items()
            assert reports.filed
            ((_, (call,)),) = open_calls(cut).items()
            outcome = interrupted_outcome(call, cut)
            assert call.tool == "turn_end" and not outcome.is_error
            assert outcome.text == (f"turn_end was accepted before the run stopped at {call.stopped_at}: "
                                    "your report is filed and stands as filed.")
            before, _ = crashed.cut(accepted - 1, "before")
            assert not report_drafts(before)[key].filed
            ((_, (call,)),) = open_calls(before).items()
            assert interrupted_outcome(call, before).is_error

    asyncio.run(go())


def test_parallel_calls_each_write_only_their_own_version_lines(tmp_path):
    """Two calls in flight at once through the door's async path (as an SDK runtime drives it): the
    version a call saved is tagged with that call and its line written before that call's own
    result, never by the other call."""
    from auto_research.guard.report import compose
    from auto_research.guard.server import Door
    from auto_research.guard.turn import TurnState
    from auto_research.harness.loop import Hook

    write, edit, _ = report_tools("worker")
    released = asyncio.Event()

    class HoldWrite(Hook):
        """Holds the write's call after its tool ran, until the edit has returned."""

        async def wrap_tool(self, ctx, run, proceed):
            outcome = await proceed(run)
            if run.call.name == write:
                await released.wait()
            return outcome

    class Lines:
        label = "analyst_worker"
        turn_id = "analyst_worker#t"

        def __init__(self) -> None:
            self.lines: list[tuple[str, dict]] = []

        async def record(self, kind, *, level, summary, data=None):
            self.lines.append((kind, dict(data or {})))

        def part(self, kind, **extra):
            return {"history": {"part": kind, "turn": self.turn_id}}

    async def go() -> None:
        async with _Crashed(tmp_path) as crashed:
            provider = crashed.provider()
            turn, host = TurnState(), Lines()
            door = Door(compose(provider, terminal=frozenset({"turn_end"}), turn=turn), turn,
                        store=lambda: crashed.run.receipts, session={}, ledger=host, wraps=[HoldWrite()])

            async def edit_then_release():
                await asyncio.sleep(0)
                while not turn.saved:
                    await asyncio.sleep(0.01)  # the write's version is saved, its call still held
                result = await door.call(edit, {"old_string": f"# summary\n{CLAIM}",
                                                "new_string": f"# summary\n{EDITED}"}, "edit_1")
                released.set()
                return result

            await asyncio.wait_for(asyncio.gather(door.call(write, {"content": report_content("worker", claim=CLAIM)}, "write_1"),
                                 edit_then_release()), 60)
            order = [(kind, data.get("call") or data.get("tool_call_id")) for kind, data in host.lines
                     if kind in ("report.saved", "tool_result")]
            # The write saved first but was held: its line waits for its own result.
            assert order == [("report.saved", "edit_1"), ("tool_result", "edit_1"),
                             ("report.saved", "write_1"), ("tool_result", "write_1")], order
            versions = {data["call"]: data["version"] for kind, data in host.lines if kind == "report.saved"}
            assert versions["write_1"] < versions["edit_1"]

    asyncio.run(go())


def _lead_provider(lead: Any) -> Any:
    """The lead's report surface as its cycle turn builds it (production's ``read_only_source`` over
    ``_make_report_workspace`` with its coding pipeline's tools, the workspace sharing the turn's
    chain's briefs, row K4); the chain files briefs and opens no link (its ``advance_chain`` unset)."""
    from auto_research.agents.react import LeadCycle, LeadCycleOutcome

    workspace = lead._make_report_workspace({})
    pipeline = lead.pipeline
    provider = lead.read_only_source(report_workspace=workspace, cycle=LeadCycle(rounds_left=1),
                                     pipeline=pipeline, extra_tools=pipeline.extra_tools(True))
    chain = pipeline.begin(enabled=True, provider=provider, messages=[],
                           outcome=LeadCycleOutcome(filed=None, author_budget=3))
    chain.advance_chain = None
    workspace.briefs = chain.briefs
    return provider


def test_queued_briefs_are_re_created_with_their_queue(tmp_path):
    """Briefs filed while a link runs wait in the cycle's queue: each is saved with its state, and a
    fresh turn's surface (which holds no brief yet) gets every brief back, in filing order, with its
    value and its queue; a saved brief the surface cannot take raises."""
    from auto_research.guard.report import RestoreError, TurnReports, report_drafts, restore_reports
    from auto_research.guard.server import Door
    from auto_research.guard.turn import TurnState
    from auto_research.guard.report import compose
    from tests.invariants.drivers import brief_step

    class Lines:
        label, turn_id = "analyst_lead", "analyst_lead#t"

        def __init__(self) -> None:
            self.rows: list[dict] = []

        async def record(self, kind, *, level, summary, data=None):
            self.rows.append({"actor": "analyst_lead", "event": f"analyst_lead.cycle.{kind}",
                              "sequence": len(self.rows) + 1, "data": dict(data or {})})

        def part(self, kind, **extra):
            return {"history": {"part": kind, "turn": self.turn_id}}

    async def go() -> None:
        async with open_run(tmp_path) as run:
            lead = run.seats["lead"]
            provider = _lead_provider(lead)
            turn, host = TurnState(), Lines()
            door = Door(compose(provider, terminal=frozenset({"turn_end"}), turn=turn), turn,
                        store=lambda: run.receipts, session={}, ledger=host)
            _, chain = brief_step("sum_band_a")
            chain["additional_links"] = [brief_step("sum_band_b")[1]["first_link"]]
            _, outcome = await door.call("author_chain", chain, "chain_1")
            assert not outcome.is_error, outcome.text
            ((_, reports),) = report_drafts(host.rows).items()
            assert list(reports.versions) == ["spec1", "spec2"] and not reports.filed

            fresh = _lead_provider(lead)
            assert fresh.report_workspace.briefs == {}
            assert restore_reports(fresh, reports) == ["spec1", "spec2"]
            briefs = fresh.report_workspace.briefs
            assert [b.value.proposed_tool_name for b in briefs.values()] == ["sum_band_a", "sum_band_b"]
            assert fresh.pipeline.chain.briefs is briefs and fresh.pipeline.chain.queue == ["spec1", "spec2"]
            assert all(b.locked_by is None and b.receipt is None and not b.bound for b in briefs.values())

            bare = lead.read_only_source(report_workspace=None)
            with pytest.raises(RestoreError, match="spec1"):
                restore_reports(bare, TurnReports(reports.instance, reports.turn,
                                                  {"spec1": reports.versions["spec1"]}))

    asyncio.run(go())


@pytest.mark.slow
def test_the_leads_brief_is_restored_filed_and_unfiled(tmp_path):
    """An approved coding link's brief is saved as its own target (``<record stem>_brief_<id>.v<k>.
    json``) with its state; over the whole ledger the turn is filed and the brief comes back locked
    with its receipt (the run's store holds it) and the result locked; cut before the acceptance,
    the turn is unfiled and the brief comes back as it stood (locked by its commit), the result
    open."""
    from auto_research.guard.report import report_drafts, restore_reports
    from tests.invariants.drivers import run_chain

    async def go() -> None:
        chain = await run_chain(tmp_path)
        assert chain.lead.filed and chain.lead.commits(), chain.lead.error
        lines = _lines(chain.run.ledger)
        rows = _rows(lines)
        unit = chain.lead.unit
        saved = [r["data"] for r in rows if r.get("actor") == unit and r["event"].endswith(".report.saved")]
        briefs = [d for d in saved if d["target"] != "result"]
        assert briefs, saved
        for entry in briefs:
            assert Path(entry["file"]).name.endswith(f"_brief_{entry['target']}.v{entry['version']}.json")
        (key, filed), = [(k, r) for k, r in report_drafts(rows).items() if k[0] == unit and r.versions]
        assert filed.filed and set(filed.versions) == {d["target"] for d in saved}
        lead = chain.run.seats["lead"]

        provider = _lead_provider(lead)
        restore_reports(provider, filed)
        (brief,) = provider.report_workspace.briefs.values()
        state = filed.versions[brief.id].state
        assert brief.locked_by == state["locked_by"] is not None and brief.receipt == state["receipt"]
        assert chain.run.receipts.get(brief.receipt) is not None
        assert provider.report_workspace.locked and provider.pipeline.chain.queue == []

        accepted = _index(rows, unit, ".turn.accepted")
        unfiled = report_drafts(rows[:accepted])[key]
        assert not unfiled.filed
        provider = _lead_provider(lead)
        restore_reports(provider, unfiled)
        (again,) = provider.report_workspace.briefs.values()
        assert again.value == brief.value and again.locked_by == unfiled.versions[again.id].state["locked_by"]
        assert not provider.report_workspace.locked

    asyncio.run(go())

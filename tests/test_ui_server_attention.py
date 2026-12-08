"""Row SV of module ui_attention (``tmp_plan_module_ui_attention.md``, main's ruling 1): the reads the agent map's
"two levels, two places" layout needs and contract C did not carry, all in ``ui/server`` (no runtime change):

- ``UnitUpdate.since``: when the status shown began (the ledger time of the row that set it), for "time in state";
- conversation entries of kind ``run`` for the run's own lines (started, resumed, and the status its end recorded),
  drawn as dividers in the thread;
- ``command`` and ``to`` on the notices of a human's command and its reply, so a steer's lines stay with its unit;
- ``waiting`` on each ``GET /api/runs`` item: the questions and reports awaiting the human, read only while the
  run's lock is held, the launch ping excluded (answered on its channel only);
- a session entry's ``brief`` (a task's brief as its receiver read it) and ``title`` (a toolkit tool's own name).

The ledgers are production's own: a run talked to through its UI socket (``tests/ui_server_runs.socket_run``) or a
scripted ``run_research`` (``spawn_run``, ``human_run``)."""

from __future__ import annotations

import pytest

from tests.test_ui_server_security import BASE, _client, _signed_in
from tests.ui_server_runs import RUN_ID, human_run, run_process, socket_run, spawn_run

ORIGIN = {"origin": BASE}
RID = "attend"


@pytest.fixture
def short_runtime(monkeypatch):
    """A runtime dir short enough for a Unix socket's path (``tests/test_ui_server_talk.py``'s)."""
    import shutil
    import tempfile

    from auto_research.env import RUNTIME_DIR_ENV

    root = tempfile.mkdtemp(prefix="arui", dir="/tmp")
    monkeypatch.setenv(RUNTIME_DIR_ENV, root)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _rows(run_id: str) -> list[dict]:
    from auto_research import run_access
    from auto_research.monitor.events import read_rows

    return list(read_rows(run_access.ledger_path(run_id)))


def _entries(rows, run_id: str):
    """The conversation the stream sends for ``rows``: production's fold over the run's segments."""
    from auto_research import run_access
    from ui.server.fold import RunView

    lookup = run_access.receipts(run_id)
    view = RunView(segments=lambda text: run_access.segments(text, lookup), alive=True)
    view.apply(rows)
    return [e.data for e in view.snapshot() if e.type == "conversation"]


def _units(rows):
    from ui.server.fold import RunView

    view = RunView(segments=lambda text: [], alive=True)
    view.apply(rows)
    return {e.data.instance: e.data for e in view.snapshot() if e.type == "unit"}


# ── quick ────────────────────────────────────────────────────────────────────────────────────


def test_a_commands_notices_name_the_command_and_a_steers_target(short_runtime):
    """A steer and a stop sent from the browser: the human's command line and the run's reply to it are notices
    naming their command; both of the steer's name the unit it went to (its reply's line names none, so the
    fold carries the target from the command before it)."""
    with socket_run(RID, commands=True):
        app = _signed_in(_client())
        app.post(f"/api/runs/{RID}/steer", headers=ORIGIN, json={"to": "nobody", "text": "use 2-8 keV"})
        app.post(f"/api/runs/{RID}/stop", headers=ORIGIN, json={})
    rows = _rows(RID)
    lines = [r["sequence"] for r in rows if r["event"] in ("hitl.command", "hitl.command.reply")]
    assert len(lines) == 4, "premise: two commands, each with its reply"
    notices = {e.seq: e for e in _entries(rows, RID)}
    assert [(notices[s].kind, notices[s].command, notices[s].to) for s in lines] == [
        ("notice", "steer", "nobody"), ("notice", "steer", "nobody"), ("notice", "stop", None), ("notice", "stop", None)]
    others = [e for e in notices.values() if e.seq not in lines]
    assert all(e.command is None and e.to is None for e in others)


def test_the_runs_list_counts_what_awaits_the_human_while_the_run_lives(short_runtime):
    """``waiting`` counts the open questions of a live run (its lock held); the launch ping never counts; an
    answered question no longer counts; a run whose lock is not held reads 0 whatever its ledger holds."""
    from auto_research.hitl.router import PREFLIGHT, question_line
    from auto_research.schemas import HumanQuery

    def waiting() -> int:
        (item,) = [r for r in _signed_in(_client()).get("/api/runs").json() if r["id"] == RID]
        return item["waiting"]

    def asked() -> list[str]:
        return [r["data"]["query_id"] for r in _rows(RID) if r["event"] == "channel.message"
                and r["data"].get("to") == "human" and r["actor"] != PREFLIGHT]

    with socket_run(RID) as run:
        # a seat's question, as its ``message(to="human")`` puts it (the router records the line)
        reply = run.call(run.router.send("reviewer", "human", "Which band?"))
        assert reply[1] is False, reply
        # the launch ping, as the launch records it (``hitl.resolve``)
        ping = HumanQuery(kind="blocked", message="Reply to confirm this run's channel.", asked_by=PREFLIGHT)
        run.call(run.monitor.record("channel", "channel.message", level=3, actor=PREFLIGHT, summary="the launch ping",
                                    data=question_line(ping)))
        assert waiting() == 0, "no lock held: the list reads no ledger's questions"
        with run_process(RID):
            assert waiting() == 1, "the open question counts; the launch ping does not"
            run.call(run.router.send("analyst_lead", "human", "And the model?"))
            assert waiting() == 2
            answered = _signed_in(_client()).post(f"/api/runs/{RID}/answer", headers=ORIGIN,
                                                  json={"query_id": asked()[0], "text": "2-8 keV"})
            assert answered.json()["ok"] is True, answered.text
            assert waiting() == 1
        assert waiting() == 0


def test_a_resume_is_one_divider_and_a_refused_end_none():
    """Guard (added after its code): a run stopped, resumed (the resume's own ``run.start``, then its
    ``run.resume``), refused once and finished reads started, stopped, resumed, finished: the resume's
    ``run.start`` adds no entry and a refused end none. The rows are the run's own lines as
    ``tests/test_ui_server_fold.py``'s ``END_LEDGERS`` write them."""
    from ui.server.fold import RunView

    lines = ["run.start", ("end", "stopped"), "run.start", "run.resume", ("end", "refused"), ("end", "finished")]
    rows = []
    for seq, line in enumerate(lines, start=1):
        event, data = (line, {}) if isinstance(line, str) else ("run.end", {"status": line[1]})
        rows.append({"sequence": seq, "event": event, "team": "run", "actor": "run", "data": data,
                     "created_at": f"2026-12-07T00:00:{seq:02d}Z"})
    view = RunView(segments=lambda text: [], alive=False)
    view.apply(rows)
    marks = [(e.data.seq, e.data.run) for e in view.snapshot() if e.type == "conversation"]
    assert marks == [(1, "started"), (2, "stopped"), (4, "resumed"), (6, "finished")]


def test_a_title_is_given_only_where_its_call_can_be_told(tmp_path, monkeypatch):
    """Guard (review ui_attention_SV finding 2, added after its code): the session route's ``title`` over
    run_access's answers (the session as ``run_access.session`` returns it, the ledger's tool-result lines and the
    receipts they name, in production's shapes). Turn ``w#1`` runs a toolkit tool ``c1``, a harness tool ``c2``
    (its receipt records no toolkit), a toolkit call ``c3`` refused before it ran (no receipt), toolkit calls
    ``c4`` and ``c5``. Turn ``w#2`` carries ``w#1``'s calls in its seed and makes its own ``c1``, another toolkit
    tool (a scripted model's ids repeat): ``c1`` twice in ``w#2`` has no title, ``c2`` and ``c3`` keep their
    none, the seeded ``c4``, one result line in the unit, has its name, and the seeded ``c5``, whose id a later
    turn ``w#3`` uses again, has none (which line is its own cannot be told)."""
    from datetime import datetime, timezone

    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.schemas import Receipt
    from auto_research.schemas.run_view import SessionEntry, SessionTurn, SessionView

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path))
    ledger = run_access.ledger_path(RID)
    ledger.parent.mkdir(parents=True)
    ledger.write_text("", encoding="utf-8")

    def receipt(handle: str, produced_by: str, toolkit: str | None) -> Receipt:
        return Receipt(handle=handle, kind="result", path=tmp_path / handle, sha256="0" * 64, produced_by=produced_by,
                       created_at=datetime.now(timezone.utc), toolkit=toolkit)

    receipts = {"w:r1": receipt("w:r1", "research_toolkit.demo_utils.band_pa_summary", "research_toolkit"),
                "w:r2": receipt("w:r2", "read_file", None),
                "w:r4": receipt("w:r4", "research_toolkit.other_utils.count_rows", "research_toolkit"),
                "w:r5": receipt("w:r5", "research_toolkit.demo_utils.count_rows", "research_toolkit"),
                "w:r6": receipt("w:r6", "research_toolkit.demo_utils.write_band_table", "research_toolkit"),
                "w:r7": receipt("w:r7", "research_toolkit.demo_utils.plot_band_ratio", "research_toolkit")}
    lines = [("w#1", "c1", "research_toolkit_demo_utils_band_pa_summary", "w:r1"), ("w#1", "c2", "read_file", "w:r2"),
             ("w#1", "c3", "research_toolkit_demo_utils_band_pa_summary", None),
             ("w#1", "c4", "research_toolkit_other_utils_count_rows", "w:r4"),
             ("w#1", "c5", "research_toolkit_demo_utils_count_rows", "w:r5"),
             ("w#2", "c1", "research_toolkit_demo_utils_write_band_table", "w:r6"),
             ("w#3", "c5", "research_toolkit_demo_utils_plot_band_ratio", "w:r7")]
    rows = [{"sequence": n, "event": "analyst.brief.tool_result", "actor": "w", "created_at": "2026-12-08T00:00:00Z",
             "data": {"tool": tool, "tool_call_id": call, "text": "",
                      "history": {"part": "tool_result", "turn": turn, "result_receipt": handle}}}
            for n, (turn, call, tool, handle) in enumerate(lines, start=1)]

    def calls(*ids: tuple[str, str]) -> list[SessionEntry]:
        return [SessionEntry(kind=kind, name=tool, call_id=call) for call, tool in ids
                for kind in ("tool_call", "tool_result")]

    first = calls(*((call, tool) for turn, call, tool, _ in lines if turn == "w#1"))
    view = SessionView(run_id=RID, instance="w", turns=[
        SessionTurn(id="w#1", event="analyst.brief.turn_start", entries=first),
        SessionTurn(id="w#2", event="analyst.brief.turn_start", entries=[*first, *calls(("c1", lines[5][2]))])])
    monkeypatch.setattr(run_access, "session", lambda run_id, instance: view)
    monkeypatch.setattr(run_access, "rows_from", lambda run_id, offset: (rows, 0))
    monkeypatch.setattr(run_access, "receipts", lambda run_id: receipts)
    turns = _signed_in(_client()).get(f"/api/runs/{RID}/units/w/session").json()["turns"]
    titled = [[(e["call_id"], e["title"]) for e in turn["entries"] if e["kind"] == "tool_call"] for turn in turns]
    assert titled == [[("c1", "band_pa_summary"), ("c2", None), ("c3", None), ("c4", "count_rows"), ("c5", "count_rows")],
                      [("c1", None), ("c2", None), ("c3", None), ("c4", "count_rows"), ("c5", None), ("c1", None)]]
    assert [e["title"] for e in turns[0]["entries"] if e["call_id"] == "c1"] == ["band_pa_summary"] * 2


# ── slow: production's runs ──────────────────────────────────────────────────────────────────


@pytest.mark.slow
def test_a_units_since_is_the_time_of_the_row_that_set_its_status(tmp_path, monkeypatch):
    """The worker's ``since`` is the time of the row that set what it shows: its turn's start while it works,
    its turn's end once filed; a unit opened and never briefed reads since its opening."""
    rows = spawn_run(tmp_path, monkeypatch)
    start = next(i for i, r in enumerate(rows) if r["event"] == "unit.turn.start" and r["actor"] == "band_worker")
    working = _units(rows[: start + 1])["band_worker"]
    assert (working.status, working.since) == ("working", rows[start]["created_at"])
    end = max(i for i, r in enumerate(rows) if r["event"] == "unit.turn.end" and r["actor"] == "band_worker")
    filed = _units(rows)["band_worker"]
    assert (filed.status, filed.since) == ("filed", rows[end]["created_at"])
    opened = next(r for r in rows if r["event"] == "unit.spawn" and r["actor"] == "analyst_lead")
    lead = _units(rows)["analyst_lead"]
    assert (lead.status, lead.since) == ("not_started", opened["created_at"])


@pytest.mark.slow
def test_the_runs_own_lines_are_dividers_in_the_conversation(tmp_path, monkeypatch):
    """A run started and finished: a ``run`` entry at its ``run.start`` (started) and at its ``run.end``
    (finished), in ledger order with the conversation; no other entry is of kind ``run``."""
    rows = human_run(tmp_path, monkeypatch)
    entries = _entries(rows, RUN_ID)
    marks = [(e.seq, e.run) for e in entries if e.kind == "run"]
    start = next(r["sequence"] for r in rows if r["event"] == "run.start")
    end = next(r["sequence"] for r in rows if r["event"] == "run.end")
    assert marks == [(start, "started"), (end, "finished")]
    assert [e.seq for e in entries] == sorted(e.seq for e in entries)
    assert all(e.run is None for e in entries if e.kind != "run")


@pytest.mark.slow
def test_a_sessions_task_carries_its_brief_and_a_toolkit_call_its_title(tmp_path, monkeypatch):
    """The worker's session: its brief turn's task entry holds the brief its parent wrote, as segments; its
    toolkit call and result hold the tool's own name; the reviewer's ``spawn`` call, no toolkit tool, holds
    none."""
    rows = spawn_run(tmp_path, monkeypatch)
    app = _signed_in(_client())
    session = app.get(f"/api/runs/{RUN_ID}/units/band_worker/session").json()
    entries = [e for turn in session["turns"] for e in turn["entries"]]
    tasks = [e for e in entries if e["kind"] == "user" and e.get("brief")]
    assert tasks, "the brief turn's task carries its brief"
    text = "".join(s.get("text") or s.get("shown") or "" for s in tasks[0]["brief"])
    assert "Run the band position-angle summary on" in text and "report the band ratio it returns" in text
    assert "brief_receipt" not in text, "the brief alone, not the task's whole text"
    calls = [e for e in entries if e["kind"] in ("tool_call", "tool_result") and e.get("title")]
    assert {e["title"] for e in calls} == {"band_pa_summary"}
    reviewer = app.get(f"/api/runs/{RUN_ID}/units/reviewer/session").json()
    spawned = [e for t in reviewer["turns"] for e in t["entries"] if e["kind"] == "tool_call" and e["name"] == "spawn"]
    assert spawned and all(e.get("title") is None for e in spawned)

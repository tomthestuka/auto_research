"""A unit's runtime session after a process death (Phase 3 step 5, row R2e; design R1 §3; probe P12).

A session driver records each runtime session (``session.open``, ``session.closed``) and keeps its
home in the run folder, so a turn the run stopped in goes on in its own session in a new process
(``Runtime.resume``), and so does the kept turn a text resumes there; a session that cannot be
reopened is started anew from the ledger's rebuild, recorded (``session.reseed``).

The seats are production's (``tests.invariants.drivers``), on production's ``SessionDriver``; the
runtime is the scripted one (``tests.runtimes``) given a session id and a home its conversation
survives in, as an SDK's transcript survives its process; the production adapters' own resume
parts (what a transcript or rollout says to book and answer, their refusals) are driven directly.
"A new process" is R2d's (``tests.test_unit_resume``): the ledger cut where a kill leaves it, the
unit restored from it, a new driver.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from auto_research.harness.runtime import SessionNotResumable
from auto_research.models.types import ModelMessage, ModelResponse, ToolResultMessage, ToolResultPart
from auto_research.units.runtime import SESSION_CLOSED, SESSION_OPEN, SESSION_RESEED, SessionDriver
from tests.invariants.drivers import open_run, report_tools
from tests.runtimes import scripted
from tests.doubles import ScriptedRuntime
from tests.test_unit_resume import _batch_script, _cut, _fresh_process, _of, _onto, _rows, _task


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


class Sessioned(ScriptedRuntime):
    """A scripted session with an id and a home (:attr:`HOMES`: each session's conversation, as an
    SDK's transcript outlives its process). Its resume holds the conversation as a resumed SDK
    session does: up to the response whose calls were in flight, those answered with the door's
    interrupted answers (Codex's injected outputs). ``resumable=False``: its home is gone."""

    HOMES: dict[str, list] = {}

    def __init__(self, unit: Any, *, resumable: bool = True, **options: Any) -> None:
        super().__init__(unit, **options)
        self.resumable = resumable
        self.session_id: str | None = None
        self.home: Path | None = None
        self.resumed: dict | None = None

    async def start(self, spec: Any) -> None:
        await super().start(spec)
        self.session_id = f"session-{len(self.HOMES) + 1}"
        self.HOMES[self.session_id] = self.conversation
        await spec.on_session({"session_id": self.session_id, "reason": spec.reason})

    async def resume(self, spec: Any, session: dict) -> None:
        if not self.resumable:
            raise SessionNotResumable("its home is gone")
        await super().start(spec)
        held = [m for m in self.HOMES[session["session_id"]]
                if not (isinstance(m, ModelMessage) and m.role == "system")]
        answers = session["answers"]
        cut = max(i for i, m in enumerate(held) if isinstance(m, ModelResponse)
                  and any(c.id in answers for c in m.tool_calls))
        calls = [c for c in held[cut].tool_calls if c.id in answers]
        self.conversation += [*held[: cut + 1], ToolResultMessage(results=[
            ToolResultPart(tool_call_id=c.id, name=c.name, content=answers[c.id], is_error=True) for c in calls])]
        self.session_id, self.resumed = session["session_id"], dict(session)
        self.HOMES[self.session_id] = self.conversation
        await spec.on_session({"session_id": self.session_id, "reason": "resume", "injected": [c.id for c in calls]})


def _on_sessions(unit: Any, factory: Any) -> None:
    unit.driver = SessionDriver(unit, factory)  # a new process holds a new driver


def _killed_mid_batch(run: Any, tmp_path: Path, factory: Any) -> tuple[Any, str, Path, int]:
    """The worker's keyed turn ran on ``factory``'s sessions; the run is cut right after the batch's
    first call started (its ``tool_call`` line), the worker restored from the cut in a new process."""
    worker = run.seats["worker"]
    rows = _rows(run.ledger)
    turn = _of(rows, worker.agent_key, "unit.turn.start")[0]["data"]["turn"]
    index = next(i for i, r in enumerate(rows) if r.get("actor") == worker.agent_key
                 and r["event"].endswith(".tool_call") and r["data"]["tool"] == "web_search")
    cut = _cut(run, tmp_path, index)
    _onto(worker, run, cut)
    _fresh_process(worker, _rows(cut))
    _on_sessions(worker, factory)
    return worker, turn, cut, index


# ── a turn killed mid door call goes on in its own session ────────────────────────────────────


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_turn_killed_mid_door_call_goes_on_in_its_recorded_session_and_files(tmp_path):
    async def scenario() -> None:
        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            factory = scripted(Sessioned)
            _on_sessions(worker, factory)
            model.load(_batch_script(run))
            filed = await worker.run_brief(_task(), sender="analyst_lead", key="k")
            first = factory.sessions[0]
            [opened] = _of(_rows(run.ledger), worker.agent_key, SESSION_OPEN)
            assert opened["data"]["session_id"] == first.session_id and opened["data"]["reason"] == "fresh"
            assert opened["data"]["runtime"] == "scripted" and opened["data"]["tools_sha256"]

            worker, turn, cut, index = _killed_mid_batch(run, tmp_path, factory)
            _, _, end = report_tools("worker")
            model.load([(end, {"summary": "filed"})])
            again = await worker.run_brief(_task(), sender="analyst_lead", key="k")
            after = _rows(cut)[index + 1:]
            assert again.model_dump(exclude={"figures"}) == filed.model_dump(exclude={"figures"})

            resumed = factory.sessions[-1]
            # The recorded session, reopened: its id, its turn's interrupted calls answered, the
            # dead process's requests to book (its turn was unfinished).
            assert resumed.resumed["session_id"] == first.session_id and resumed.resumed["unfinished"]
            answered = {r["data"]["tool_call_id"]: r["data"]["text"] for r in after
                        if r.get("actor") == worker.agent_key and r["event"].endswith(".tool_result")
                        and r["data"].get("interrupted")}
            assert len(answered) == 2 and all(resumed.resumed["answers"][k] == v for k, v in answered.items())
            [line] = _of(after, worker.agent_key, SESSION_OPEN)
            assert (line["data"]["turn"], line["data"]["reason"], line["data"]["session_id"]) == (
                turn, "resume", first.session_id)
            assert sorted(line["data"]["injected"]) == sorted(answered)
            assert not _of(after, worker.agent_key, SESSION_RESEED)
            # The resumed session opened on the restart text, with no history replayed: the model
            # read its own conversation, the interrupted answers, then the restart.
            assert resumed.sent and resumed.sent[0].startswith("The run restarted at")
            assert resumed.spec.history == ()
            last = model.sent[-1]
            assert "was interrupted when the run stopped" in last.results_text()
            assert "The run restarted at" in last.user_text()
            # The same turn files; a crash grants no budget.
            [ended] = _of(after, worker.agent_key, "unit.turn.end")
            assert (ended["data"]["turn"], ended["data"]["outcome"]) == (turn, "filed")
            filing = [r for r in after if r.get("actor") == worker.agent_key and r["event"].endswith(".filed")]
            before = [r for r in _rows(run.ledger) if r.get("actor") == worker.agent_key
                      and r["event"].endswith(".filed")]
            assert filing[0]["data"]["budget_used"] == before[0]["data"]["budget_used"]

    asyncio.run(scenario())


@pytest.mark.slow  # a driver run: a jailed shell server
@pytest.mark.parametrize("why", ["refused", "unrecorded"])
def test_a_session_that_cannot_be_reopened_starts_anew_from_the_ledger_recorded(why, tmp_path):
    """Its home gone (the runtime refuses), or no session on the ledger (a runtime that reported
    none): the turn's session starts anew seeded with the conversation the ledger rebuilds, the
    interrupted answers and the restart text included, recorded ``session.reseed`` with its reason;
    never a silent fresh start."""
    async def scenario() -> None:
        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            factory = scripted(Sessioned if why == "refused" else ScriptedRuntime)
            _on_sessions(worker, factory)
            model.load(_batch_script(run))
            filed = await worker.run_brief(_task(), sender="analyst_lead", key="k")
            again_factory = scripted(Sessioned, resumable=False)
            worker, turn, cut, index = _killed_mid_batch(run, tmp_path, again_factory)
            _, _, end = report_tools("worker")
            model.load([(end, {"summary": "filed"})])
            again = await worker.run_brief(_task(), sender="analyst_lead", key="k")
            after = _rows(cut)[index + 1:]
            assert again.model_dump(exclude={"figures"}) == filed.model_dump(exclude={"figures"})

            [reseed] = _of(after, worker.agent_key, SESSION_RESEED)
            reason = "its home is gone" if why == "refused" else "no session of the turn is on the ledger"
            assert reseed["data"]["turn"] == turn and reseed["data"]["reason"] == reason
            [line] = _of(after, worker.agent_key, SESSION_OPEN)
            assert line["data"]["reason"] == "reseed" and line["data"]["turn"] == turn
            session = again_factory.sessions[-1]
            assert session.resumed is None
            seeded = "\n".join(getattr(m, "content", "") or "" for m in session.spec.history) + "\n".join(
                p.content for m in session.spec.history for p in getattr(m, "results", ()))
            assert "was interrupted when the run stopped" in seeded
            assert session.sent[0].startswith("The run restarted at")
            [ended] = _of(after, worker.agent_key, "unit.turn.end")
            assert (ended["data"]["turn"], ended["data"]["outcome"]) == (turn, "filed")

    asyncio.run(scenario())


# ── the kept turn a text resumes in a new process ──────────────────────────────────────────────


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_restored_kept_turn_resumes_its_recorded_session_and_a_closed_one_is_recorded(tmp_path):
    async def scenario() -> None:
        async with open_run(tmp_path) as run:
            worker = run.seats["worker"]
            factory = scripted(Sessioned)
            _on_sessions(worker, factory)
            assert (await run.turn("worker", run.file_script("worker"))).filed
            first = factory.sessions[0]
            await worker.driver.close()  # the run's teardown
            [closed] = _of(_rows(run.ledger), worker.agent_key, SESSION_CLOSED)
            assert closed["data"]["session_id"] == first.session_id

            _fresh_process(worker, _rows(run.ledger))
            _on_sessions(worker, factory)
            first.HOMES[first.session_id].append(ModelMessage(role="user", content="(kept)"))
            _, _, end = report_tools("worker")
            # Its resume needs the dangling-call cut of a killed turn only; a filed one has none.
            original = Sessioned.resume

            async def whole(self, spec, session):  # the kept conversation as the home holds it
                await ScriptedRuntime.start(self, spec)
                self.conversation += [m for m in self.HOMES[session["session_id"]]
                                      if not (isinstance(m, ModelMessage) and m.role == "system")]
                self.session_id, self.resumed = session["session_id"], dict(session)
                await spec.on_session({"session_id": self.session_id, "reason": "resume"})

            Sessioned.resume = whole
            try:
                resumed = await run.resume("worker", [(end, {"summary": "answered"})], sender="lead")
            finally:
                Sessioned.resume = original
            assert resumed.error is None, resumed.error
            session = factory.sessions[-1]
            assert session.resumed["session_id"] == first.session_id and not session.resumed["unfinished"]
            line = [e for e in resumed.events if e.get("actor") == worker.agent_key and e["event"] == SESSION_OPEN]
            assert [e["data"]["reason"] for e in line] == ["resume"]
            # It opened on the text, its kept conversation unrepeated.
            assert "Please read this and answer." in session.sent[0] and session.spec.history == ()

    asyncio.run(scenario())


# ── the production adapters' own parts ─────────────────────────────────────────────────────────


def _assistant(mid: str, output: int, **extra: Any) -> str:
    return json.dumps({"type": "assistant", "message": {
        "id": mid, "model": extra.get("model", "claude-sonnet-5"), "content": [],
        "usage": {"input_tokens": 1000, "cache_read_input_tokens": 0, "output_tokens": output}}})


def test_a_claude_transcript_books_each_request_once_after_what_an_earlier_resume_booked(tmp_path):
    """P12: the dead CLI process reported no result, so its requests are booked from its
    transcript: each request once (its last entry), the CLI's synthetic answer not at all, and
    after a second death only the requests past the first resume's booking."""
    from auto_research.models.types import RoleModelConfig
    from auto_research.observability.costs import install_cost_meter
    from auto_research.units.runtimes.claude_agent_sdk import ClaudeAgentRuntime

    member = RoleModelConfig(name="m", provider="anthropic", model="claude-sonnet-5")
    transcript = tmp_path / "s.jsonl"
    transcript.write_text("\n".join([
        json.dumps({"type": "user", "message": {"role": "user", "content": "task"}}),
        _assistant("m1", 10), _assistant("m1", 50),  # one request streamed as two entries
        _assistant("m2", 20),
        _assistant("x", 0, model="<synthetic>"),
        '{"type": "assistant", "message": {"id": "m3"',  # a torn last line
    ]))

    async def go():
        meter = install_cost_meter(run_id="r2e-book")
        runtime = ClaudeAgentRuntime.__new__(ClaudeAgentRuntime)
        runtime.unit = SimpleNamespace(role="worker", definition=None, model=SimpleNamespace(config=member))
        runtime._unbooked, runtime._open, runtime._streamed, runtime.booked_through = [], None, None, None
        first = await runtime._book_transcript(transcript, None)
        spent = meter.total_usd
        second = await runtime._book_transcript(transcript, first["booked_through"])
        lost = await runtime._book_transcript(transcript, "not-in-it")
        return first, spent, second, lost, meter.total_usd

    first, spent, second, lost, total = asyncio.run(go())
    assert first == {"booked": 2, "booked_through": "m2"}
    assert spent == pytest.approx(2 * 1000 * 2.0 / 1e6 + (50 + 20) * 10.0 / 1e6)
    assert second["booked"] == 0 and lost["booked"] == 0 and total == spent


def test_a_codex_rollout_names_its_dangling_calls_and_the_responses_never_booked(tmp_path):
    from auto_research.units.runtimes.openai_codex import _rollout_state

    def item(kind: str, call: str) -> str:
        return json.dumps({"type": "response_item", "payload": {"type": kind, "call_id": call}})

    def usage(output: int) -> str:
        return json.dumps({"type": "token_usage_record", "payload": {"usage": {
            "input_tokens": 100, "cached_input_tokens": 40, "output_tokens": output}}})

    rollout = tmp_path / "rollout-x-thread.jsonl"
    rollout.write_text("\n".join([
        item("function_call", "a"), usage(1), item("function_call_output", "a"),  # drained, booked
        item("function_call", "b"), item("function_call", "c"), usage(7),  # in flight at the kill
        item("function_call_output", "b"), '{"type": "resp',
    ]))
    dangling, unbooked = _rollout_state(rollout)
    assert dangling == ["c"]
    # Each response was booked as it ended (``rawResponse/completed``, U1): with no count its close
    # recorded, none is booked again; past a recorded count, the rest are.
    assert unbooked == []
    assert [(u.output_tokens, u.input_tokens, u.cache_read_tokens)
            for u in _rollout_state(rollout, 1)[1]] == [(7, 60, 40)]


def test_a_codex_rollout_carries_its_conversation_into_a_new_thread_in_order(tmp_path):
    """Ruling 2026-11-23 (main): a Codex resume is a new thread started with raw events, carrying the
    old rollout's Responses items in order; Codex's own developer message stays the new thread's."""
    from auto_research.units.runtimes.openai_codex import _rollout_items

    rows = [{"type": "session_meta", "payload": {"id": "t"}},
            {"type": "response_item", "payload": {"type": "message", "role": "developer", "content": []}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"text": "task"}]}},
            {"type": "turn_context", "payload": {}},
            {"type": "response_item", "payload": {"type": "reasoning", "encrypted_content": "x"}},
            {"type": "response_item", "payload": {"type": "function_call", "call_id": "a", "name": "n"}},
            {"type": "token_usage_record", "payload": {"usage": {}}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "a", "output": "o"}}]
    rollout = tmp_path / "rollout-x-t.jsonl"
    rollout.write_text("\n".join(json.dumps(r) for r in rows) + '\n{"type": "response_it')
    assert [(i["type"], i.get("role")) for i in _rollout_items(rollout)] == [
        ("message", "user"), ("reasoning", None), ("function_call", None), ("function_call_output", None)]


@pytest.mark.parametrize("module", ["claude_agent_sdk", "openai_codex"])
def test_an_sdk_session_whose_record_is_gone_is_not_resumable(module, tmp_path, monkeypatch):
    """A missing transcript (Claude) or rollout (Codex) in the session's kept home refuses the resume
    before any process starts, so the driver reseeds."""
    import importlib

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path))
    mod = importlib.import_module(f"auto_research.units.runtimes.{module}")
    cls = mod.ClaudeAgentRuntime if module == "claude_agent_sdk" else mod.CodexRuntime
    runtime = cls.__new__(cls)
    runtime.unit = SimpleNamespace(role="worker", agent_key="analyst_worker_0",
                                   monitor=SimpleNamespace(run_id="r2e-gone"))
    with pytest.raises(SessionNotResumable, match="is not in its home"):
        asyncio.run(runtime.resume(SimpleNamespace(), {"session_id": "s1", "unfinished": True}))
    home = tmp_path / "runs" / "r2e-gone" / ".sessions" / "analyst_worker_0"
    assert home.is_dir() and (home.stat().st_mode & 0o777) == 0o700


def test_the_sessions_folder_is_in_no_units_write_place(tmp_path, monkeypatch):
    """Ruling 2026-11-23: the homes live in the run folder, in no unit's own folder (a unit's only
    write place): ``.sessions`` cannot be an instance's path segment."""
    from auto_research.units.run import _SEGMENT
    from auto_research.units.runtimes import SESSIONS_FOLDER, session_home

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path))
    assert not _SEGMENT.fullmatch(SESSIONS_FOLDER)
    assert session_home("r", "lead/c1") == tmp_path / "runs" / "r" / SESSIONS_FOLDER / "lead" / "c1"


# ── an SDK turn's ledger rebuilds to its shadow transcript (closes a step-3 gap) ───────────────


class Capturing(SessionDriver):
    """Production's driver; each turn's shadow transcript (what ``loop`` returns) is kept."""

    def __init__(self, unit: Any, factory: Any) -> None:
        super().__init__(unit, factory)
        self.shadows: list[list] = []

    async def loop(self, **kwargs: Any) -> tuple[list, list, list]:
        out = await super().loop(**kwargs)
        self.shadows.append(list(out[0]))
        return out


class Losing(ScriptedRuntime):
    """A runtime whose own tool ``hang`` never answers (its result is lost)."""

    def _emit(self, event: Any) -> None:
        from auto_research.harness.runtime import ToolResult

        if not (isinstance(event, ToolResult) and event.name == "hang"):
            super()._emit(event)


def _history_rows(path: Path, actor: str) -> list[dict]:
    from auto_research.agents.history import HISTORY_KEY

    return [r for r in _rows(path) if r.get("actor") == actor and HISTORY_KEY in (r.get("data") or {})]


def _encoded(messages: list) -> list:
    from auto_research.agents.history import encode_message

    return [encode_message(m) for m in messages]


def _turn_of(rows: list[dict]) -> str:
    return next(r["data"]["history"]["turn"] for r in rows if r["data"]["history"]["part"] == "turn_start")


@pytest.mark.slow  # a driver run: a jailed shell server
@pytest.mark.parametrize("ending", ["filed", "not_returned"])
def test_an_sdk_turns_ledger_rebuilds_to_its_shadow_transcript(ending, tmp_path):
    """Every batch an SDK turn placed is on the ledger (``results_end``), a call that never returned
    with the answer the turn placed for it: the conversation rebuilt from the ledger is the shadow
    transcript, message for message (before step 5 R2e it held no tool result at all)."""
    from auto_research.agents.history import rebuild
    from tests.invariants.drivers import CLAIM, report_content

    async def scenario() -> tuple[list, list]:
        async with open_run(tmp_path) as run:
            worker = run.seats["worker"]
            worker.driver = Capturing(worker, scripted(Losing if ending == "not_returned" else ScriptedRuntime))
            write, _, end = report_tools("worker")
            script = _batch_script(run) if ending == "filed" else [
                *run.evidence_steps("worker"), (write, {"content": report_content("worker", claim=CLAIM)}),
                [(end, {"summary": "filed"}), ("hang", {})]]
            turn = await run.turn("worker", script)
            assert turn.filed, turn.error
            rows = _history_rows(run.ledger, worker.agent_key)
            return worker.driver.shadows[-1], rebuild(rows)[_turn_of(rows)].messages

    shadow, rebuilt = asyncio.run(scenario())
    assert any(isinstance(m, ToolResultMessage) for m in shadow)
    assert _encoded(rebuilt) == _encoded(shadow)
    if ending == "not_returned":
        last = [m for m in shadow if isinstance(m, ToolResultMessage)][-1]
        assert [p.name for p in last.results] == ["turn_end", "hang"] and "was not run" in last.results[1].content


@pytest.mark.slow  # a driver run: a jailed shell server
def test_out_of_order_results_rebuild_in_call_order_and_a_wrong_batch_still_raises(tmp_path):
    from auto_research.agents.history import HistoryError, rebuild

    async def scenario() -> tuple[list, list[dict]]:
        async with open_run(tmp_path) as run:
            worker = run.seats["worker"]
            worker.driver = Capturing(worker, scripted())
            run._model("worker").load(_batch_script(run))
            await worker.run_brief(_task(), sender="analyst_lead")
            return worker.driver.shadows[-1], _history_rows(run.ledger, worker.agent_key)

    shadow, rows = asyncio.run(scenario())
    parts = [r["data"]["history"]["part"] for r in rows]
    closes = [i for i, p in enumerate(parts) if p == "results_end"]
    # The two-call batch (web_search, list_env): its result lines are the two before its close.
    close = next(c for c in closes if parts[c - 1] == parts[c - 2] == "tool_result" and parts[c - 3] == "model")
    first, second = rows[close - 2], rows[close - 1]
    swapped = [*rows[: close - 2], second, first, *rows[close:]]
    assert _encoded(rebuild(swapped)[_turn_of(rows)].messages) == _encoded(shadow)
    for wrong in ([*rows[: close - 1], *rows[close:]],  # one missing
                  [*rows[:close], first, *rows[close:]],  # one answered twice
                  [*rows[: close], {**first, "data": {**first["data"], "tool_call_id": "other", "history": {
                      **first["data"]["history"]}}}, *rows[close:]]):  # an extra answer
        with pytest.raises(HistoryError):
            rebuild(wrong)

    # A text shown while the batch was open (a steer the runtime took mid-batch) follows its results;
    # on a ledger cut before the batch closed it is still there, at the end.
    turn = _turn_of(rows)
    steer = {"actor": rows[0]["actor"], "event": "x.analyze.steer",
             "data": {"message": "a steer taken mid-batch", "history": {"part": "user", "turn": turn}}}
    steered = [*rows[: close - 2], steer, *rows[close - 2:]]
    messages = rebuild(steered)[turn].messages
    at = next(i for i, m in enumerate(messages) if isinstance(m, ModelMessage) and m.content == steer["data"]["message"])
    assert isinstance(messages[at - 1], ToolResultMessage) and len(messages[at - 1].results) == 2
    cut = rebuild(steered[: close + 1])[turn].messages  # through the batch's results, no close
    assert isinstance(cut[-1], ModelMessage) and cut[-1].content == steer["data"]["message"]


@pytest.mark.slow  # a driver run: a jailed shell server
def test_an_sdk_units_turn_boundary_record_sees_its_tool_results(tmp_path):
    """Step 3's turn-boundary record of an SDK unit is forked over its earlier turn rebuilt from the
    ledger (``compaction.earlier_turns``): that turn now holds the results its tools returned."""
    from auto_research.agents import compaction

    async def scenario() -> Any:
        async with open_run(tmp_path) as run:
            worker = run.seats["worker"]
            worker.driver = SessionDriver(worker, scripted())
            assert (await run.turn("worker", [*run.evidence_steps("worker"), *run.file_script("worker")])).filed
            return await compaction.earlier_turns(worker)

    earlier = asyncio.run(scenario())
    results = [p for m in earlier.messages if isinstance(m, ToolResultMessage) for p in m.results]
    assert results and any(p.name.startswith("research_toolkit") and not p.is_error for p in results)


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_text_steered_in_mid_batch_rebuilds_where_the_shadow_transcript_has_it(tmp_path):
    """A text the runtime takes while a batch runs is recorded then (its ``user`` part before the
    batch's results); the rebuild places it after the batch, as the shadow transcript does."""
    from auto_research.agents.history import rebuild

    async def scenario() -> tuple[list, list]:
        async with open_run(tmp_path) as run:
            worker = run.seats["worker"]
            worker.driver = Capturing(worker, scripted())
            script = _batch_script(run)
            batch = next(i for i, item in enumerate(script) if isinstance(item, list))

            def deliver(sent):
                run.control.add_steer(worker.agent_key, "a note from the lead", sender="lead", kind="message")
                return script[batch]

            turn = await run.turn("worker", [*script[:batch], deliver, *script[batch + 1:]])
            assert turn.filed, turn.error
            rows = _history_rows(run.ledger, worker.agent_key)
            return worker.driver.shadows[-1], rebuild(rows)[_turn_of(rows)].messages

    shadow, rebuilt = asyncio.run(scenario())
    at = next(i for i, m in enumerate(shadow) if isinstance(m, ModelMessage) and "a note from the lead" in m.content)
    assert isinstance(shadow[at - 1], ToolResultMessage)
    assert _encoded(rebuilt) == _encoded(shadow)


# ── review fixes (R2e review) ──────────────────────────────────────────────────────────────────


class Booking(Sessioned):
    """A session that books as a production adapter does: what it booked by its close is its
    ``booked_through``; a resume is handed the latest the ledger records."""

    def __init__(self, unit: Any, **options: Any) -> None:
        super().__init__(unit, **options)
        self.booked_through = "booked-at-close"


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_stopped_session_records_what_it_booked_and_its_resume_books_past_it(tmp_path):
    """A /stop closes the session (``session.closed`` with what its close booked) while the turn is
    unfinished; the resume is handed that mark, so nothing the close booked is booked again."""
    async def scenario() -> tuple[dict, list[dict]]:
        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            factory = scripted(Booking)
            _on_sessions(worker, factory)
            model.load(_batch_script(run))
            await worker.run_brief(_task(), sender="analyst_lead", key="k")
            await worker.driver.close()
            rows = _rows(run.ledger)
            closed = next(r for r in rows if r["event"] == SESSION_CLOSED)
            index = next(i for i, r in enumerate(rows) if r.get("actor") == worker.agent_key
                         and r["event"].endswith(".tool_call") and r["data"]["tool"] == "web_search")
            cut = tmp_path / "stopped.jsonl"  # the teardown's close came after the stop, mid-turn
            cut.write_text("".join(json.dumps(r) + "\n" for r in [*rows[: index + 1], closed]), encoding="utf-8")
            _onto(worker, run, cut)
            _fresh_process(worker, _rows(cut))
            _on_sessions(worker, factory)
            _, _, end = report_tools("worker")
            model.load([(end, {"summary": "filed"})])
            await worker.run_brief(_task(), sender="analyst_lead", key="k")
            return factory.sessions[-1].resumed, closed

    resumed, closed = asyncio.run(scenario())
    assert closed["data"]["booked_through"] == "booked-at-close"
    assert resumed["booked_through"] == "booked-at-close" and resumed["unfinished"]


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_kept_turn_whose_resume_died_mid_way_goes_on_in_that_resume_in_its_session(tmp_path):
    """A resume of the kept turn the process died in (step 5 R2h, D2: a unit the run stopped mid-turn
    resumes mid-turn): the new process goes on with that resume, in its own turn id, in the kept turn's
    session reopened; no turn starts anew and no session is reseeded."""
    async def scenario() -> tuple[Any, list[dict]]:
        async with open_run(tmp_path) as run:
            worker = run.seats["worker"]
            factory = scripted(Sessioned)
            _on_sessions(worker, factory)
            assert (await run.turn("worker", run.file_script("worker"))).filed
            _, _, end = report_tools("worker")
            await run.resume("worker", [("list_peers", {}), (end, {"summary": "answered"})], sender="lead")
            rows = _rows(run.ledger)
            starts = [i for i, r in enumerate(rows) if r.get("actor") == worker.agent_key
                      and r["event"] == "unit.turn.start" and r["data"]["action"] == "resume"]
            index = next(i for i, r in enumerate(rows) if i > starts[-1] and r.get("actor") == worker.agent_key
                         and r["event"].endswith(".tool_call"))
            cut = _cut(run, tmp_path, index)
            _onto(worker, run, cut)
            _fresh_process(worker, _rows(cut))
            _on_sessions(worker, factory)
            again = await run.resume("worker", [(end, {"summary": "answered again"})], sender="lead")
            return again, _rows(cut)[index + 1:], rows[starts[-1]]["data"]["turn"]

    again, after, died = asyncio.run(scenario())
    assert again.error is None, again.error
    assert not [r for r in after if r["event"] in (SESSION_RESEED, "unit.turn.start")]
    assert [(r["data"]["reason"], r["data"]["turn"]) for r in after if r["event"] == SESSION_OPEN] == [("resume", died)]
    (end,) = [r for r in after if r["event"] == "unit.turn.end"]
    assert end["data"]["turn"] == died and end["data"]["outcome"] == "filed"


def _transcript(tmp_path: Path) -> Path:
    def entry(kind: str, uuid: str, parent: str | None, message: dict, **extra: Any) -> str:
        return json.dumps({"type": kind, "uuid": uuid, "parentUuid": parent, "sessionId": "s",
                           "cwd": "/home/ar", "message": message, **extra})

    def use(call: str) -> dict:
        return {"id": "m1", "role": "assistant", "content": [{"type": "tool_use", "id": call, "name": "x", "input": {}}],
                "usage": {"input_tokens": 1}}

    lines = [entry("user", "u0", None, {"role": "user", "content": "task"}),
             entry("assistant", "a1", "u0", use("c1")),
             entry("assistant", "a2", "a1", use("c2")),
             entry("user", "r1", "a1", {"role": "user", "content": [
                 {"type": "tool_result", "tool_use_id": "c1", "content": "c1 returned", "is_error": False}]}),
             entry("user", "s1", "r1", {"role": "user", "content": "a steer the CLI took"}),
             entry("assistant", "a3", "s1", {"id": "m2", "role": "assistant", "content": [{"type": "text", "text": "half"}],
                                             "usage": {"input_tokens": 1}})]  # a request the ledger never recorded
    path = tmp_path / "s.jsonl"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_a_claude_transcript_is_cut_to_the_ledgers_turn_and_answered_with_its_texts(tmp_path):
    """Review (3), (4): the request the ledger never recorded is cut; a call that returned keeps the
    CLI's own result; an interrupted one takes the ledger's answer (a tool's own text included),
    never the CLI's generic one; the texts the ledger showed after the batch follow."""
    from auto_research.units.runtimes.claude_agent_sdk import _rewrite_tail

    path = _transcript(tmp_path)
    tail = {"calls": ["c1", "c2"], "results": {"c1": {"text": "c1 returned", "is_error": False},
                                               "c2": {"text": "ignored", "is_error": True}},
            "texts": ["the note the ledger shows"]}
    written = _rewrite_tail(path, tail, {"c2": "spawn: the child analyst_worker_0/c2 is up."})
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert written == 3 and [r["uuid"] for r in rows[:3]] == ["u0", "a1", "a2"]
    assert rows[3]["uuid"] == "r1"  # the CLI's own result of the call that returned
    answer = rows[4]["message"]["content"][0]
    assert answer == {"type": "tool_result", "content": "spawn: the child analyst_worker_0/c2 is up.",
                      "is_error": True, "tool_use_id": "c2"}
    assert rows[4]["parentUuid"] == rows[4]["sourceToolAssistantUUID"] == "a2" and rows[4]["sessionId"] == "s"
    assert rows[5]["message"]["content"] == "the note the ledger shows" and rows[5]["parentUuid"] == rows[4]["uuid"]
    assert len(rows) == 6 and not any(r.get("uuid") in ("s1", "a3") for r in rows)
    with pytest.raises(SessionNotResumable, match="does not hold the ledger's last request"):
        _rewrite_tail(path, {"calls": ["c9"]}, {})


def test_a_codex_rollout_is_cut_to_the_ledgers_turn_and_every_unanswered_call_gets_its_text():
    from auto_research.units.runtimes.openai_codex import _ledger_tail

    items = [{"type": "message", "role": "user", "content": []},
             {"type": "function_call", "call_id": "a"}, {"type": "function_call", "call_id": "b"},
             {"type": "function_call_output", "call_id": "a", "output": "a returned"},
             {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "steer"}]},
             {"type": "reasoning"}, {"type": "function_call", "call_id": "z"}]  # a response never recorded
    tail = {"calls": ["a", "b"], "results": {"a": {"text": "a returned"},
                                             "b": {"text": "b was not run: the turn ended."}}, "texts": ["note"]}
    kept, ours = _ledger_tail(items, tail, {})
    assert [i.get("call_id") or i.get("type") for i in kept] == ["message", "a", "b", "a", "b", "message"]
    assert kept[3]["output"] == "a returned" and kept[4]["output"] == "b was not run: the turn ended."
    assert ours == ["b"] and kept[5]["content"][0]["text"] == "note"


def test_a_claude_close_marks_what_it_booked_and_the_resume_books_nothing_twice(tmp_path):
    """Review (1): the requests a close books are marked; a resume past that mark books none of them
    again, and a second death books only what the resumed process streamed."""
    from auto_research.models.types import ModelUsage, RoleModelConfig
    from auto_research.observability.costs import install_cost_meter
    from auto_research.units.runtimes.claude_agent_sdk import ClaudeAgentRuntime

    member = RoleModelConfig(name="m", provider="anthropic", model="claude-sonnet-5")
    transcript = tmp_path / "s.jsonl"
    transcript.write_text("\n".join([_assistant("m1", 10), _assistant("m2", 20)]))

    async def go():
        meter = install_cost_meter(run_id="r2e-close")
        runtime = ClaudeAgentRuntime.__new__(ClaudeAgentRuntime)
        runtime.unit = SimpleNamespace(role="worker", definition=None, model=SimpleNamespace(config=member))
        runtime._open, runtime.booked_through = None, None
        runtime._unbooked, runtime._streamed = [ModelUsage(input_tokens=1000), ModelUsage(input_tokens=1000)], "m2"
        await runtime._book_unfinished()  # the close
        at_close = meter.total_usd
        again = await runtime._book_transcript(transcript, runtime.booked_through)
        with transcript.open("a") as handle:  # the resumed process streams m3, then dies
            handle.write("\n" + _assistant("m3", 5))
        second = await runtime._book_transcript(transcript, again["booked_through"])
        return runtime.booked_through, at_close, again, second, meter.total_usd

    mark, at_close, again, second, total = asyncio.run(go())
    assert again["booked"] == 0 and second == {"booked": 1, "booked_through": "m3"}
    assert total == pytest.approx(at_close + 1000 * 2.0 / 1e6 + 5 * 10.0 / 1e6)


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_compaction_due_on_the_rebuilt_context_runs_before_the_first_request_after_a_restart(tmp_path, monkeypatch):
    """Review (5): a death mid-batch skipped the check our loop makes at an iteration's top; at the
    restart the trigger reads the rebuilt context first, compacts it (our adapter's fork, no session
    is up) and the session starts anew on the record, recorded, before any request."""
    from auto_research.harness import context
    from tests.test_session_compaction import _compaction, _sections, _window

    _compaction(monkeypatch)

    async def scenario() -> tuple[Any, list[dict], list]:
        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            factory = scripted(Sessioned)
            _on_sessions(worker, factory)
            model.load(_batch_script(run))
            await worker.run_brief(_task(), sender="analyst_lead", key="k")
            worker, turn, cut, index = _killed_mid_batch(run, tmp_path, factory)
            _window(worker, tokens=24_000, max_tokens=1_000)  # forced line 24k - 1k - 13k = 10k; C5 ~20.5k fits (6a S: one analyst prompt with its coordination section)
            _, _, end = report_tools("worker")
            model.load([ModelResponse(stop="end_turn", parsed=_sections()), (end, {"summary": "filed"})])
            await worker.run_brief(_task(), sender="analyst_lead", key="k")
            return factory.sessions[-1], _rows(cut)[index + 1:], model.sent

    session, after, sent = asyncio.run(scenario())
    [reseed] = [r for r in after if r["event"] == SESSION_RESEED]
    assert reseed["data"]["reason"] == "a compaction was due on the context rebuilt at the restart"
    assert [r for r in after if r["event"].endswith(".compaction")]
    assert session.resumed is None and context.is_compaction_message(ModelMessage(role="user", content=session.sent[0]))
    assert context.is_compaction_message(sent[-1].messages[-1]) or any(
        context.is_compaction_message(m) for m in sent[-1].messages)

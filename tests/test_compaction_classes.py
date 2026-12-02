"""Class-based compaction (Phase 3 step 1, B5b; user rulings 2026-11-19) and its record layout
(B5c; user rulings 2026-11-20).

Driven through real role turns: an analyst worker's own loop (``AgentRole._react_loop``) over a
production ``ReadOnlyToolProvider`` (its turn_end composed by the loop's report surface), with the
run's receipt store, its ledger and its inbox. Faked only: the provider network beneath a real
``ModelHandle`` (:class:`_Provider`), which answers the seat's turns and its compaction fork from one
script. What is asserted is what the model was sent and what the ledger replays.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from auto_research.agents import compaction, history
from auto_research.agents.react import ReadOnlyToolProvider, ToolOutcome
from auto_research.agents.roles import AnalystAgent
from auto_research.env import CompactionConfig
from auto_research.harness import context
from auto_research.models.types import (
    ModelHandle,
    ModelMessage,
    ModelResponse,
    ModelUsage,
    RoleModelConfig,
    ToolCall,
    ToolResultMessage,
)
from auto_research.monitor import RunMonitor
from auto_research.provenance.store import ReceiptStore
from auto_research.run_control import RunControl
from tests.fixtures.toolkit import RECORDED_COMMIT

KEY = "analyst_worker_0"
RULING = "keep the band at 2-8 keV"
PEER = "the lead asks: which band did you fit?"


def _config(monkeypatch, **kw):
    cfg = CompactionConfig(enabled=True, **kw)
    monkeypatch.setattr("auto_research.env.compaction_config", lambda: cfg)


def _member(window: int = 100_000) -> RoleModelConfig:
    """A member whose forced line is ``window`` - 21k (79k by default): its adapter puts no output
    cap on a request (``providers.output_limit``), so the full 20k reserve and the 13k margin come
    off a window 12k larger than ``window``."""
    return RoleModelConfig(name="m", provider="deepseek", model="deepseek-flash",
                           context_tokens=window + 12_000)


class _Provider:
    """The network: each call answered from a script (an item, or a callable over what was sent);
    every call kept with its keyword arguments."""

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[tuple[list, dict]] = []

    async def call(self, messages, config, **kwargs):
        self.calls.append((list(messages), kwargs))
        if not self.script:
            raise AssertionError("a model call past the end of the script: " + "; ".join(
                ("fork" if k.get("schema") else "turn") + ":" + str(getattr(m[-1], "content", ""))[:60]
                for m, k in self.calls))
        item = self.script.pop(0)
        return item(list(messages), kwargs) if callable(item) else item

    def turns(self):
        return [(m, k) for m, k in self.calls if k.get("schema") is None]

    def forks(self):
        return [(m, k) for m, k in self.calls if k.get("schema") is not None]


def _fit(i: int, prompt: int = 0, *, error: bool = False) -> ModelResponse:
    return ModelResponse(stop="tool_use", content=f"I fit model {i} next.",
                         tool_calls=[ToolCall(id=f"f{i}", name="fit",
                                              arguments={"i": i, "fail": error})],
                         usage=ModelUsage(input_tokens=prompt))


END = ModelResponse(stop="tool_use", tool_calls=[ToolCall(id="end", name="turn_end")])


def _sections(**over):
    return {"analysis": "pass", "done": "Fitted the model; see the receipts.",
            "open_items": "None", "current_work": "Fitting, as asked: \"fit the spectrum\".",
            "next_steps": "File the report.",
            "trajectory": "Because the task asked for a fit, therefore the simplest model came first.",
            "needed": [], "paper_digests": [], **over}


def _fork(**over):
    """A fork answer; a callable item, so a ``needed`` of ``"last"`` names the newest receipt."""
    def answer(messages, kwargs):
        sections = _sections(**over)
        if sections["needed"] == ["last"]:
            handles = [p.receipt for m in messages if isinstance(m, ToolResultMessage)
                       for p in m.results if p.receipt]
            sections["needed"] = handles[-1:]
        return ModelResponse(stop="end_turn", parsed=sections)
    return answer


class _Seat:
    """An analyst worker seat on a production read-only provider, with the run's store, ledger
    and inbox; ``fit`` is a toolkit-shaped tool whose output the runtime mints as evidence."""

    def __init__(self, tmp_path, script, *, member=None, result_chars=2_000, documents=None):
        self.provider = _Provider(script)
        self.monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=3)
        self.store = ReceiptStore.for_run(tmp_path / "run")
        self.worker = AnalystAgent(
            model=ModelHandle(role="analyst", provider=self.provider,
                              config=member or _member()),
            prompt="w", monitor=self.monitor)
        self.worker.agent_key = KEY
        self.worker.receipts = self.store
        self.worker.run_control = RunControl()
        self.result_chars = result_chars
        self.documents = documents or []
        fit_def = {"name": "fit", "description": "fit a model",
                   "input_schema": {"type": "object",
                                    "properties": {"i": {}, "fail": {}}}}
        self.tools = ReadOnlyToolProvider(
            roots=[tmp_path], include_text_search=False, include_open_paper=False,
            turn_end_validator=lambda: [], receipts=self.store, receipt_source=KEY,
            extra_tools=[(fit_def, self._fit)])

    async def _fit(self, args):
        i = args.get("i")
        call_id = f"call-{i}-{len(self.store.receipts())}"
        if args.get("fail"):  # a toolkit failure is receipted too, flagged failed
            text = f"fit {i} failed: the model did not converge. " + "trace " * 80
            self.store.mint(source=KEY, kind="result", produced_by="research_toolkit.fit_utils.fit", toolkit_commit=RECORDED_COMMIT,
                            data=text, call_id=call_id, failed=True)
            return ToolOutcome(text=text, is_error=True, receipt_call_id=call_id)
        text = json.dumps({"chi2": 1.25 + i, "rows": [{"x": 1}] * 3, "pad": "z" * self.result_chars})
        self.store.mint(source=KEY, kind="result", produced_by="research_toolkit.fit_utils.fit", toolkit_commit=RECORDED_COMMIT,
                        data=text, call_id=call_id)
        return ToolOutcome(text=text, receipt_call_id=call_id, documents=list(self.documents))

    def turn(self, seed=None, *, resume_session=None):
        seed = seed or [ModelMessage(role="system", content="w"),
                        ModelMessage(role="user", content="TASK: fit the spectrum")]
        return asyncio.run(self.worker._react_loop(
            seed_messages=seed, tools=self.tools, action="analyze", cap=30,
            terminal_tools=frozenset({"turn_end"}), task_receipt="input:h1",
        ))

    def events(self, suffix):
        rows = [json.loads(line) for line in self.monitor.jsonl_path.read_text().splitlines()]
        return [r["data"] for r in rows if r["event"].endswith(suffix)]


def _sent_after_compaction(seat):
    return next(m for m, _ in seat.provider.turns()
                if any(context.is_compaction_message(x) for x in m))


def _compaction_text(messages) -> str:
    (text,) = [m.content for m in messages if context.is_compaction_message(m)]
    return text


# ── the rebuilt context: layout, order, verbatim C4, replay ─────────────────────────────────


def test_a_forced_compaction_rebuilds_the_context_in_the_record_layout_ending_on_a_user_turn(
        tmp_path, monkeypatch):
    _config(monkeypatch)
    seat = _Seat(tmp_path, [_fit(0, 50_000), _fit(1, 85_000), _fork(needed=["last"]), END])
    seat.worker.run_control.add_steer(KEY, RULING, sender="human", kind="steer")
    seat.worker.run_control.add_steer(KEY, PEER, sender="analyst_lead", kind="message")
    seat.turn()

    (fork_messages, fork_kwargs) = seat.provider.forks()[0]
    # The fork: the live conversation unchanged plus one instruction, tools declared and refused.
    live = seat.provider.turns()[1][0]
    assert fork_messages[:len(live)] == live and fork_messages[-1].role == "user"
    assert fork_kwargs["tool_choice"] == "none" and fork_kwargs["tools"]
    assert fork_kwargs["schema"] is compaction.CompactionSections
    assert fork_kwargs["cache_prefix"] is True
    # The instruction carries the tag index code wrote, so the trajectory cites real moments.
    instruction = fork_messages[-1].content
    assert "The moments of this session you can cite" in instruction
    assert re.search(r"\[r1 t\d+ @\d\d:\d\d\] fit", instruction)

    after = _sent_after_compaction(seat)
    # C5 | C4 (the task object) | the compaction message: no assistant turn, no tool call.
    assert [type(m).__name__ for m in after[:3]] == ["ModelMessage"] * 3
    assert after[0].role == "system" and after[1].content == "TASK: fit the spectrum"
    assert not any(isinstance(m, (ModelResponse, ToolResultMessage)) for m in after[:3])
    text = _compaction_text(after)
    order = [text.index(h) for h in (context.H_PINNED, context.H_MILESTONES, context.H_THREAD,
                                     context.H_STANDS, context.H_PATH, context.H_CALLS)]
    assert order == sorted(order), "B2, B3, B5+6, B9, B10, B11 in that order"
    assert text.rstrip().split("\n")[-1].startswith(context.RESUME_LINE)
    blocks = context.parse_compaction(text)
    # The human's ruling, pinned and in the one thread, word for word and tagged.
    ruling = re.compile(r"- \[r1 @\d\d:\d\d\] human → you: \"" + re.escape(RULING) + '"')
    assert ruling.search(blocks[context.H_PINNED][context.S_RULINGS])
    thread = context._block_text(blocks[context.H_THREAD])
    assert ruling.search(thread) and re.search(
        r"- \[r1 @\d\d:\d\d\] analyst_lead → you: \"" + re.escape(PEER), thread)
    assert thread.index(RULING) < thread.index(PEER), "one thread, in the order shown"
    assert re.match(r"---- r1 · \d{4}-\d\d-\d\d ----", thread), "the date on the round header"
    # B11: one index line per call, tagged, naming its receipt and nothing else (ruling
    # 2026-12-01: no arguments, no output); the result the fork named needed is marked to reopen.
    stubs = [line for line in text.split("\n") if re.match(r"- \[r1 t\d+ @\d\d:\d\d\] fit ", line)]
    assert len(stubs) == 2 and all(re.fullmatch(
        r"- \[r1 t\d+ @\d\d:\d\d\] fit → " + KEY + r":r\d+( · " + re.escape(context.NEEDED_MARK) + ")?", s)
        for s in stubs)
    assert context.NEEDED_MARK in stubs[-1] and context.NEEDED_MARK not in stubs[0]
    assert '"pad": "' + "z" * 2_000 not in text
    # B10 the fork's trajectory, placed whole.
    assert "therefore the simplest model came first" in blocks[context.H_PATH][None]


def test_the_ledger_replays_exactly_what_each_call_was_sent(tmp_path, monkeypatch):
    _config(monkeypatch)
    seat = _Seat(tmp_path, [_fit(0, 50_000), _fit(1, 85_000), _fork(), _fit(2), END])
    seat.turn()
    (turn,) = history.turns_for(seat.monitor.jsonl_path, KEY).values()
    assert [[history.encode_message(m) for m in c.messages] for c in turn.calls] == [
        [history.encode_message(m) for m in sent] for sent, _ in seat.provider.turns()]
    (event,) = seat.events(".analyze.compaction")
    assert event["history"]["op"] == "compact" and event["history"]["version"] == 2
    # Measured, uncapped: per-class sizes before and after, the window share freed.
    assert set(event["before"]) == set(event["after"]) == {"c1", "c2", "c3", "c4", "c5", "runtime"}
    assert event["freed_share"] > 0 and event["mode"] == "fork" and event["trigger"] == "forced"
    # The next call's cache tokens are recorded against the compaction.
    (cache,) = seat.events(".analyze.compaction_cache")
    assert cache["number"] == 1 and "cache_write_tokens" in cache["usage"]


def test_old_ledgers_replay_the_retired_segment_boundary_shape():
    system, task = ModelMessage(role="system", content="s"), ModelMessage(role="user", content="t")
    calls = [ModelResponse(tool_calls=[ToolCall(id="a", name="fit")]), ModelMessage(role="user", content="x")]
    part = {"op": "compact", "head": [0], "kept": [], "task": 1, "tail_start": 3, "summary": "S"}
    out = compaction.apply_compaction([system, task, *calls], part)
    assert out[:2] == [system, task] and out[2].content.startswith(compaction.RECEIPT_SUMMARY_NOTE)
    assert out[3] is calls[1]


# ── carry-forward, digests, fallback ────────────────────────────────────────────────────────


def test_a_second_compaction_carries_the_first_ones_record_forward(tmp_path, monkeypatch):
    _config(monkeypatch)
    seat = _Seat(tmp_path, [_fit(0, 85_000), _fork(done="First compaction's progress."),
                            _fit(1, 85_000), _fork(done="Second compaction's progress."), END])
    seat.worker.run_control.add_steer(KEY, PEER, sender="analyst_lead", kind="message")
    seat.turn()
    texts = [_compaction_text(m) for m, _ in seat.provider.turns()
             if any(context.is_compaction_message(x) for x in m)]
    second = texts[-1]
    assert "compaction 2" in second and "Second compaction's progress." in second
    # The first compaction's stub and the peer's text are carried, not lost.
    assert second.count(f"→ {KEY}:r") == 2 and second.count(PEER) == 1
    # The second fork read the first record in its live conversation.
    assert any("First compaction's progress." in str(m.content) for m in seat.provider.forks()[1][0]
               if isinstance(m, ModelMessage))


def test_a_paper_digest_replaces_the_paper_which_is_not_attached_again(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    import hashlib

    from auto_research.schemas import DocumentRef

    _config(monkeypatch)
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 a paper")
    paper = DocumentRef(path=pdf, title="A paper", mime_type="application/pdf",
                                     created_at=datetime(2026, 11, 19, tzinfo=UTC),
                                     sha256=hashlib.sha256(pdf.read_bytes()).hexdigest())
    receipt = None

    def digest(messages, kwargs):
        return ModelResponse(stop="end_turn", parsed=_sections(paper_digests=[
            {"handle": receipt.handle, "digest": 'Reports the slope {{%s "slope"}} in Table 1.'
             % receipt.handle}]))

    seat = _Seat(tmp_path, [_fit(0, 85_000), digest, END], documents=[paper])
    receipt = seat.store.mint(source="lib", kind="paper", produced_by="read_paper", path=pdf)
    seat.worker._paper_handle = lambda document: receipt.handle
    seat.turn()
    after = _sent_after_compaction(seat)
    text = _compaction_text(after)
    assert f"- {receipt.handle}: Reports the slope" in text
    assert not any(getattr(m, "documents", None) for m in after), "the PDF left the context"
    assert re.search(r"\] fit → " + KEY + r":r\d+$", text, re.M), "the call that opened it, indexed"
    assert paper.title == "A paper"


def test_a_forks_citation_problems_are_marked_in_place_never_discarded(tmp_path, monkeypatch):
    """Ruling 2026-11-20: the check never discards the fork's output. Bare numbers stay as written
    and go unnoted (a typed number is text, value boxes 2026-11-28: the record is navigation, never
    evidence), an unknown handle is marked in place, one in needed is left out, a tag no moment
    carries is marked; no retry is spent on them."""
    _config(monkeypatch)
    bad = _fork(done="The fit gave 1.25 and 2.25, see {{nobody:r9#/chi2}}.", needed=["nobody:r9"],
                trajectory="Because of [r7 t9 @23:59], therefore the fit.")
    seat = _Seat(tmp_path, [_fit(0, 85_000), bad, END])
    seat.turn()
    assert len(seat.provider.forks()) == 1, "no retry for a citation problem"
    text = _compaction_text(_sent_after_compaction(seat))
    assert "The fit gave 1.25 and 2.25" in text and context.H_PATH in text
    assert "{{nobody:r9#/chi2}} [no receipt of this run has this handle]" in text
    assert "[r7 t9 @23:59]" + context.UNKNOWN_TAG_MARK in text
    assert context.NEEDED_MARK not in text, "an unknown handle has no stub to mark"
    (event,) = seat.events(".analyze.compaction")
    assert event["mode"] == "fork" and any("nobody:r9" in n for n in event["notes"])
    assert not any("1.25" in n for n in event["notes"]), "a typed number is text, never noted"


def test_an_incomplete_answer_is_asked_once_more_then_kept_with_none(tmp_path, monkeypatch):
    _config(monkeypatch)
    half = lambda m, k: ModelResponse(stop="end_turn", parsed={"analysis": "a", "done": "Fitted.",
                                                               "needed": [], "paper_digests": []})
    seat = _Seat(tmp_path, [_fit(0, 85_000), half, half, END])
    seat.turn()
    forks = seat.provider.forks()
    assert len(forks) == 2 and forks[1][0][:len(forks[0][0])] == forks[0][0], (
        "the retry repeats the first ask and adds its problems after it (cached prefix)")
    text = _compaction_text(_sent_after_compaction(seat))
    assert "Fitted." in text and context.H_PATH in text
    (event,) = seat.events(".analyze.compaction")
    assert event["mode"] == "fork" and any("kept as returned" in n for n in event["notes"])


def test_a_fork_that_raises_is_the_only_record_without_its_sections(tmp_path, monkeypatch):
    _config(monkeypatch)

    def down(messages, kwargs):
        raise RuntimeError("provider down")
    seat = _Seat(tmp_path, [_fit(0, 85_000), down, END])
    seat.turn()
    text = _compaction_text(_sent_after_compaction(seat))
    assert context.H_PATH not in text and "the runtime wrote the record alone" in text
    (event,) = seat.events(".analyze.compaction")
    assert event["mode"] == "code" and "provider down" in event["problems"][0]


# ── old-format earlier records, the first task, the task itself (fixes of 2026-11-20) ───────


OLD_TASK = '{"question": "the first question of the session", "band": "2-8 keV"}'
OLD_SEED = (
    history.TRANSCRIPT_MARK + " Each earlier tool output is one line naming the receipt view_receipt "
    "opens; figures are named by handle, the newest attached below.]\n"
    f"--- to you ---\n{OLD_TASK}\n"
    "--- to you ---\n[Message from analyst_lead] please refit with the second model\n\n"
    "(Answer the sender with message(to=\"analyst_lead\") when an answer helps.)\n"
    "--- to you ---\n[Human steer] use only the hard state\n\n(From the human: act on it.)\n"
    "--- you ---\nThe first model fails, so I try the second.\n"
    "→ you called fit {\"i\": 7}\n"
    "→ you called write_report {\"content\": \"# summary\\nan early draft " + "x" * 600 + "\"}\n"
    "→ you called write_report {\"content\": \"# what_to_probe\\nRead this first, or your first call "
    "will fail. " + "y" * 600 + "\"}\n"
    "→ you called turn_end {}\n"
    "← [earlier output] fit returned; arguments {\"i\": 7}; 900 characters. "
    "view_receipt(\"analyst_worker_0:r1\") shows it in full.\n"
    "--- to you ---\n{\"question\": \"the second question\"}"
)


def _old_seed_seat(tmp_path, script):
    seat = _Seat(tmp_path, script)
    seed = [ModelMessage(role="system", content="w"), ModelMessage(role="user", content=OLD_SEED),
            ModelMessage(role="user", content="TASK: fit the spectrum")]
    return seat, seed


def test_an_old_format_seed_is_carried_by_class_never_dropped(tmp_path, monkeypatch):
    _config(monkeypatch)
    seat, seed = _old_seed_seat(tmp_path, [_fit(0, 85_000), _fork(), END])
    seat.turn(seed)
    text = _compaction_text(_sent_after_compaction(seat))
    blocks = context.parse_compaction(text)
    # The first task, word for word, its payload as prose fields (never escaped JSON).
    assert "    question: the first question of the session\n    band: 2-8 keV" in (
        blocks[context.H_PINNED][context.S_FIRST_TASK])
    # Its texts with members join the one thread (unplaced: an old record holds no times); the
    # human's steer is pinned too.
    thread = context._block_text(blocks[context.H_THREAD])
    assert '[~r?] analyst_lead → you: "please refit with the second model' in thread
    assert 'human → you: "use only the hard state' in thread
    assert "use only the hard state" in blocks[context.H_PINNED][context.S_RULINGS]
    # Its calls are unplaced stubs, its index line carried (C1); its own words and its later
    # briefing are the fork's to summarise (ruling 2026-11-20), its drafts superseded.
    calls = context._block_text(blocks[context.H_CALLS])
    assert "- [~r?] fit → analyst_worker_0:r1" in calls.split("\n")
    assert "the second question" not in text and "so I try the second" not in text
    assert "y" * 600 not in text and "x" * 600 not in text


def test_a_turn_boundary_over_an_old_seed_pins_the_sessions_first_task(tmp_path, monkeypatch):
    _config(monkeypatch)
    seat, seed = _old_seed_seat(tmp_path, [_fit(0), END])
    seat.turn(seed)
    opening, _ = asyncio.run(seat.worker._history_seed())
    blocks = context.parse_compaction(opening[1].content)
    assert "question: the first question of the session" in blocks[context.H_PINNED][context.S_FIRST_TASK]
    # Written by code alone (a small turn), the later briefing is kept rather than summarised.
    assert "TASK: fit the spectrum" in blocks[context.H_SHOWN][context.S_BRIEFINGS]


def test_the_task_is_never_a_notice(tmp_path, monkeypatch):
    """A seed whose last user message is a notice: the compaction keeps the real task."""
    _config(monkeypatch)
    seat = _Seat(tmp_path, [_fit(0, 85_000), _fork(), END])
    seed = [ModelMessage(role="system", content="w"),
            ModelMessage(role="user", content="TASK: fit the spectrum"),
            ModelMessage(role="user", content="[Notice] analyst_worker_1 ended its resumed turn.")]
    seat.turn(seed)
    after = _sent_after_compaction(seat)
    assert after[1].content == "TASK: fit the spectrum"
    assert "ended its resumed turn" not in _compaction_text(after), "a notice is the runtime's own"


# ── the wheel: a block-level inventory that reconciles ──────────────────────────────────────


def test_the_inventory_accounts_for_every_block_once(tmp_path, monkeypatch):
    _config(monkeypatch)
    seat, seed = _old_seed_seat(tmp_path, [_fit(0, 50_000), _fit(1, 85_000), _fork(needed=["last"]), END])
    seat.worker.run_control.add_steer(KEY, PEER, sender="analyst_lead", kind="message")
    seat.turn(seed)
    (event,) = seat.events(".analyze.compaction")
    rec = event["reconciliation"]
    for cls, row in rec.items():
        assert row["before"] == row["kept"] + row["transformed"] + row["dropped"], cls
    host = compaction.context_host(seat.worker)
    live = seat.provider.forks()[0][0][:-1]
    events: list[dict] = []
    result = asyncio.run(context.compact(host, live, task_index=None, definitions=[], reason="t",
                                         number=1, use_fork=False, trace=events.append))
    inv = result.inventory
    fates = {(e["label"], e["fate"]) for e in events if e["side"] == "before"}
    assert ("a peer text", "kept verbatim") in fates
    assert ("earlier record: task", "carried verbatim") in fates
    assert ("earlier record: human", "carried verbatim") in fates
    assert ("the unit's visible text", "dropped (no fork)") in fates
    assert any(f == "stubbed by code" and l.startswith("result of fit") for l, f in fates)
    assert all(e["fate"] in context.FATE_GROUPS for e in events if e["side"] == "before")
    # The trace and the totals are one account: the seam fed both.
    for cls in context.CLASSES:
        assert sum(e["tokens"] for e in events if e["side"] == "before" and e["class"] == cls) == (
            inv["reconciliation"][cls]["before"])
        assert sum(e["tokens"] for e in events if e["side"] == "after" and e["class"] == cls) == (
            inv["reconciliation"][cls]["after"])
    assert inv["after"]["c4"] >= inv["reconciliation"]["c4"]["kept"] * 0.9, "C4 is kept"


def test_a_failure_is_one_index_line_like_any_call(tmp_path, monkeypatch):
    """Ruling 2026-12-01: every call is an index line, unconditionally; a repeated failure's words
    are in its receipt, one view_receipt away."""
    _config(monkeypatch)
    seat = _Seat(tmp_path, [_fit(0, error=True), _fit(1, 85_000, error=True), _fork(), END])
    seat.turn()
    text = _compaction_text(_sent_after_compaction(seat))
    assert "did not converge" not in text
    calls = context._block_text(context.parse_compaction(text)[context.H_CALLS])
    assert len(re.findall(r"\] fit → " + KEY + r":r\d+$", calls, re.M)) == 2


# ── triggers ────────────────────────────────────────────────────────────────────────────────


def test_a_warm_cache_under_the_line_never_compacts(tmp_path, monkeypatch):
    _config(monkeypatch, cache_ttl_s={"default": 3600.0}, cold_min_tokens=0)
    seat = _Seat(tmp_path, [_fit(i, 30_000) for i in range(4)] + [END])
    seat.turn()
    assert not seat.provider.forks() and not seat.events(".analyze.compaction")


def test_a_cold_cache_compacts_once_the_prompt_is_past_the_floor(tmp_path, monkeypatch):
    _config(monkeypatch, cache_ttl_s={"default": 0.0}, cold_min_tokens=2_000)
    seat = _Seat(tmp_path, [_fit(0, 1_000), _fork(), END], result_chars=10_000)
    seat.turn()
    (event,) = seat.events(".analyze.compaction")
    assert event["trigger"] == "cold"


def test_a_key_rotation_counts_as_a_cold_cache(tmp_path, monkeypatch):
    _config(monkeypatch, cache_ttl_s={"default": 3600.0}, cold_min_tokens=2_000)
    labels = iter(["primary", "fallback1", "fallback1", "fallback1"])
    monkeypatch.setattr(context, "_key_label", lambda member: next(labels))
    seat = _Seat(tmp_path, [_fit(0, 1_000), _fork(), END], result_chars=10_000)
    seat.turn()
    assert [e["trigger"] for e in seat.events(".analyze.compaction")] == ["cold"]


def test_one_round_larger_than_the_window_is_read_by_the_fork_as_stubs(tmp_path, monkeypatch):
    """No single round outgrows the window (user, 2026-11-20): the fork reads the conversation with
    the oversize outputs replaced by their stubs, and the compacted context fits."""
    _config(monkeypatch)
    seat = _Seat(tmp_path, [_fit(0, 1_000), _fork(), END], member=_member(30_000),
                 result_chars=400_000)
    seat.turn()
    fork_messages = seat.provider.forks()[0][0]
    results = [p.content for m in fork_messages if isinstance(m, ToolResultMessage) for p in m.results]
    assert results[0].startswith("[Replaced by its stub") and len(results[0]) < 2_000
    after = _sent_after_compaction(seat)
    assert sum(len(json.dumps(history.encode_message(m))) for m in after) < 30_000 * 3.5
    (event,) = seat.events(".analyze.compaction")
    assert event["fork_input"] == "1 output(s) stubbed to fit" and event["mode"] == "fork"


def test_text_the_runtime_restates_larger_than_the_window_ends_the_turn_naming_it(
        tmp_path, monkeypatch):
    from auto_research.agents.roles import HarnessFault

    _config(monkeypatch)
    seat = _Seat(tmp_path, [_fit(0, 1_000), _fork()], member=_member(30_000))
    seed = [ModelMessage(role="system", content="w"),
            ModelMessage(role="user", content="TASK " + "t" * 200_000)]
    with pytest.raises(HarnessFault, match="larger than the window"):
        seat.turn(seed)


# ── the turn boundary ───────────────────────────────────────────────────────────────────────


def test_the_turn_boundary_compacts_the_earlier_turn_by_the_same_mechanism(tmp_path, monkeypatch):
    _config(monkeypatch, cold_min_tokens=0)
    seat = _Seat(tmp_path, [_fit(0), END, _fork(done="Turn one fitted the model.")])
    seat.turn()
    opening, base = asyncio.run(seat.worker._history_seed())
    assert base["view"] == "compacted" and base["count"] == 0 and base["compaction"] == 1
    assert [m.role for m in opening] == ["system", "user"]
    text = opening[1].content
    assert "Turn one fitted the model." in text and "TASK: fit the spectrum" in text
    assert context.S_FIRST_TASK in text
    # The fork read the earlier turn with the tools its last call declared, refused.
    (fork_messages, kwargs) = seat.provider.forks()[0]
    assert kwargs["tool_choice"] == "none" and [t["name"] for t in kwargs["tools"]] == [
        t["name"] for t in seat.provider.turns()[-1][1]["tools"]]


def test_a_small_earlier_turn_is_compacted_by_code_alone(tmp_path, monkeypatch):
    _config(monkeypatch)  # floor 20k: the earlier turn is far below it
    seat = _Seat(tmp_path, [_fit(0), END])
    seat.turn()
    opening, base = asyncio.run(seat.worker._history_seed())
    assert not seat.provider.forks() and base["compaction"] == 1
    assert re.search(r"\] fit → " + KEY + r":r\d+$", opening[1].content, re.M)


# ── the lead's coding links, stacked ────────────────────────────────────────────────────────


def test_every_closed_link_keeps_its_record_after_a_later_link_closes(tmp_path, monkeypatch):
    """The overwrite defect (R1): each cut rewrote the same answer, so only the last link's record
    survived. Through the lead's real cycle (two links, each committed): the answer the second cut
    rewrites carries both links' records, oldest first, and the lead's facts stack them too."""
    from tests.test_chain_advance import CHAIN, FINISH, SUBMIT, _cycle

    outcome, model, built, queries, reviews, repo, store = _cycle(
        tmp_path, monkeypatch, [[CHAIN], [SUBMIT], [SUBMIT], *FINISH], verdicts=[True, True])
    assert [r.status for r in outcome.authored] == ["committed", "committed"]
    answers = [p.content for m in model.last_messages if isinstance(m, ToolResultMessage)
               for p in m.results if p.name in ("author_chain", "submit_for_review")]
    stacked = [a for a in answers if "You dispatched tool_0" in a and "You dispatched tool_1" in a]
    assert stacked and stacked[-1].index("tool_0") < stacked[-1].index("You dispatched tool_1")


# ── the providers: server compaction off ────────────────────────────────────────────────────


def test_no_request_carries_a_provider_compaction(monkeypatch):
    from auto_research.models.providers import _responses, anthropic

    assert not hasattr(anthropic, "_compaction_edit")
    assert not hasattr(_responses, "_compaction_threshold")
    import inspect

    assert "compact_" not in inspect.getsource(anthropic.AnthropicProvider.call)
    assert '"compaction"' not in inspect.getsource(_responses.ResponsesProvider.call)


def test_the_model_facing_texts_state_positive_actions():
    from tests.test_prompts import model_text_problems

    for text in (context.RESUME_LINE, json.dumps(compaction.CompactionSections.model_json_schema()),
                 json.dumps(compaction.LinkSummary.model_json_schema())):
        assert model_text_problems(text) == []

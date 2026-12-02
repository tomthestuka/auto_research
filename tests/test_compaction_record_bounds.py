"""The compaction record's bounds (user rulings 2026-12-01; ``harness.context``).

Every call is one index line (``- [tag] tool → receipt``), the last ``compaction_index_entries`` of
them kept, older ones folded into one count line but those the fork needs or cites; the last
``compaction_recent_team_messages`` texts with the team word for word, older ones one line each,
the human's always whole; the record capped at ``compaction_record_cap_tokens``, measured at the
characters per token the unit's last request showed: over it the fork is asked once more for shorter
sections, then index lines fold, then ``ContextTooLarge``.

Driven through ``context.compact`` over a ``ContextHost`` of plain callables (a bare-harness unit's
side), its fork a scripted answer: nothing faked inside the code under test.
"""

from __future__ import annotations

import asyncio
import math
import re
from datetime import UTC, datetime, timedelta

import pytest

from auto_research.agents import history
from auto_research.env import CompactionConfig
from auto_research.harness import context
from auto_research.models.types import (
    ModelMessage,
    ModelResponse,
    ModelUsage,
    RoleModelConfig,
    ToolCall,
    ToolResultMessage,
    ToolResultPart,
)

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SECTIONS = {"analysis": "a", "done": "Fitted.", "open_items": "None", "current_work": "Fitting.",
            "next_steps": "File.", "trajectory": "Simplest first.", "needed": [], "paper_digests": []}


def _config(monkeypatch, **kw):
    cfg = CompactionConfig(enabled=True, **kw)
    monkeypatch.setattr("auto_research.env.compaction_config", lambda: cfg)


class _Fork:
    """The fork's network: each call answered from a script; what it was told is kept."""

    def __init__(self, *answers):
        self.answers = list(answers) or [dict(SECTIONS)]
        self.feedback: list[str | None] = []

    async def __call__(self, messages, definitions, feedback, guide=""):
        self.feedback.append(feedback)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return ModelResponse(parsed=answer)


def _host(*, fork=None, timeline=None):
    async def record(event, *, level, summary, data=None):
        return None

    return context.ContextHost(
        label="unit", record=record,
        member=lambda: RoleModelConfig(name="m", provider="deepseek", model="deepseek-flash",
                                       context_tokens=1_000_000),
        window=lambda m: 1_000_000, encode=history.encode_message,
        part=lambda kind, *, turn, **extra: {}, fork=fork,
        timeline=(lambda: timeline) if timeline is not None else (lambda: None),
        result_label=lambda part: part.receipt,
        classify=lambda m: ("peer" if str(m.content).startswith("[peer] ")
                            else "human" if str(m.content).startswith("[human] ") else "other"),
        speaker=lambda m: (("lead", str(m.content)[7:]) if str(m.content).startswith("[peer] ")
                           else ("human", str(m.content)[8:]) if str(m.content).startswith("[human] ")
                           else None),
    )


def _calls(n: int, *, timeline: context.Timeline | None = None, prompt: int = 0) -> list:
    """``n`` calls to ``fit``, each answered with a long output its receipt holds."""
    out: list = []
    for i in range(1, n + 1):
        out.append(ModelResponse(stop="tool_use", usage=ModelUsage(input_tokens=prompt),
                                 tool_calls=[ToolCall(id=f"c{i}", name="fit", arguments={"i": i})]))
        out.append(ToolResultMessage(results=[ToolResultPart(
            tool_call_id=f"c{i}", name="fit", content="z" * 500 + f" result {i}", receipt=f"w:r{i}")]))
        if timeline is not None:
            timeline.calls[f"c{i}"] = context.Moment("r1", T0 + timedelta(minutes=i), turn=i)
    return out


def _seed() -> list:
    return [ModelMessage(role="system", content="S"), ModelMessage(role="user", content="TASK")]


def _compact(host, messages, **kw):
    return asyncio.run(context.compact(host, messages, task_index=1, definitions=[], reason="forced",
                                       number=1, **kw))


def _calls_block(text: str) -> list[str]:
    return context._block_text(context.parse_compaction(text)[context.H_CALLS]).split("\n")


def test_every_call_is_one_index_line_naming_its_receipt(monkeypatch):
    _config(monkeypatch)
    messages = [*_seed(), *_calls(2), ModelResponse(tool_calls=[ToolCall(id="x", name="list_dir",
                                                                         arguments={"path": "/a"})]),
                ToolResultMessage(results=[ToolResultPart(tool_call_id="x", name="list_dir", content="a\nb")])]
    text = _compact(_host(), messages, use_fork=False).text
    assert [line for line in _calls_block(text) if line.startswith("- ")] == [
        "- [~r?] fit → w:r1", "- [~r?] fit → w:r2", "- [~r?] list_dir → no receipt"]
    assert "z" * 100 not in text and '"i": 1' not in text and '"path"' not in text


def test_index_lines_past_the_bound_fold_into_one_count_line_but_needed_and_cited_stay(monkeypatch):
    _config(monkeypatch, index_entries=4)
    line = context.Timeline()
    messages = [*_seed(), *_calls(12, timeline=line)]
    cited = context.tag(line.calls["c3"], turn=True)
    fork = _Fork({**SECTIONS, "needed": ["w:r2", "peer:r9"], "trajectory": f"Because of {cited}, therefore."})
    result = _compact(_host(fork=fork, timeline=line), messages)
    entries = [x for x in _calls_block(result.text) if x.startswith("- ")]
    assert entries[0] == (f"- {context.tag(line.calls['c1'], turn=True)}–"
                          f"{context.tag(line.calls['c8'], turn=True)}: 6 earlier calls; each output by "
                          "its receipt (view_receipt)")
    kept = [re.search(r"→ (\S+)", x).group(1) for x in entries[1:]]
    assert kept == ["w:r2", "w:r3", "w:r9", "w:r10", "w:r11", "w:r12"]
    assert entries[1].endswith(context.NEEDED_MARK) and cited in entries[2]
    assert context.UNKNOWN_TAG_MARK not in result.text, "the cited tag still names a line"
    assert "needed: peer:r9 names no index line of this record" in result.notes


def test_a_carried_count_line_and_carried_full_stubs_stay_index_lines(monkeypatch):
    """A later compaction merges the carried count; a full stub an older record wrote becomes an
    index line (its output lines dropped), its receipt kept."""
    _config(monkeypatch, index_entries=2)
    old = (f"{context.COMPACTION_HEAD} (compaction 1; forced).]\n\n{context.H_CALLS}\n"
           "- [r0 t1 @08:00]–[r0 t5 @08:04]: 5 earlier calls; each output by its receipt (view_receipt)\n"
           "---- r0 · 2026-12-01 ----\n"
           '- [r0 t6 @08:05] fit {"i": 6} → w:r6 (evidence) · 2,000 characters · ok · keys {chi2}\n'
           '- [r0 t7 @08:06] read_file {"path": "/x"} → no receipt · 9,000 characters · ok; its first '
           "1,500 characters:\n    zzzz\n\n" + context.RESUME_LINE)
    messages = [*_seed(), ModelMessage(role="user", content=old), *_calls(3)]
    entries = [x for x in _calls_block(_compact(_host(), messages, use_fork=False).text)
               if x.startswith("- ")]
    assert entries == [
        "- [r0 t1 @08:00]–[~r?]: 8 earlier calls; each output by its receipt (view_receipt)",
        "- [~r?] fit → w:r2", "- [~r?] fit → w:r3"]
    text = "\n".join(context._terse_lines(old.split(context.H_CALLS)[1], keep_marks=True))
    assert "- [r0 t6 @08:05] fit → w:r6" in text and "- [r0 t7 @08:06] read_file → no receipt" in text
    assert "zzzz" not in text


def test_older_team_texts_are_one_line_each_and_the_humans_stay_whole(monkeypatch):
    _config(monkeypatch, recent_team_messages=2)
    texts = [ModelMessage(role="user", content=f"[peer] text {i} cites {{{{w:r{i}#/x}}}} at length")
             for i in range(1, 5)]
    human = ModelMessage(role="user", content="[human] keep the band at 2-8 keV")
    messages = [*_seed(), texts[0], human, *texts[1:], *_calls(1)]
    events: list[dict] = []
    result = _compact(_host(), messages, use_fork=False, trace=events.append)
    thread = context._block_text(context.parse_compaction(result.text)[context.H_THREAD])
    assert '- [~r?] lead → you: [an earlier text, folded by the runtime; it names w:r1]' in thread
    assert '- [~r?] lead → you: [an earlier text, folded by the runtime; it names w:r2]' in thread
    assert 'human → you: "keep the band at 2-8 keV"' in thread
    assert "text 3 cites" in thread and "text 4 cites" in thread and "text 1 cites" not in thread
    fates = [e["fate"] for e in events if e["side"] == "before" and e["label"] == "a peer text"]
    assert fates.count("folded to one line by code") == 2 and fates.count("kept verbatim") == 2


def test_over_the_cap_the_fork_is_asked_once_more_for_shorter_sections(monkeypatch):
    _config(monkeypatch, record_cap_tokens=2_000)
    fork = _Fork({**SECTIONS, "done": "long " * 3_000}, dict(SECTIONS))
    result = _compact(_host(fork=fork), [*_seed(), *_calls(3)])
    assert len(fork.feedback) == 2 and fork.feedback[0] is None
    assert "over its cap of 2,000" in fork.feedback[1]
    assert result.attempts[-1]["shorter"] is True and "long long" not in result.text
    assert result.record_tokens <= 2_000 and result.sections["done"] == "Fitted."
    # An answer no shorter than the first is not taken.
    _config(monkeypatch, record_cap_tokens=2_000, index_entries=0)
    longer = _Fork({**SECTIONS, "done": "long " * 3_000}, {**SECTIONS, "done": "longer " * 3_000})
    with pytest.raises(context.ContextTooLarge):
        _compact(_host(fork=longer), [*_seed(), *_calls(3)])
    events: list = []
    _config(monkeypatch, record_cap_tokens=4_650)
    kept = _compact(_host(fork=_Fork({**SECTIONS, "done": "long " * 3_000},
                                     {**SECTIONS, "done": "longer " * 3_000})), [*_seed(), *_calls(30)],
                    trace=events.append)
    assert kept.sections["done"].startswith("long long") and kept.attempts[-1]["shorter"] is True
    assert sum(1 for e in events if e["side"] == "before" and e["label"] == "tool declarations") == 1, \
        "the trace holds the record built, once"


def test_then_index_lines_fold_and_past_that_the_unit_fails(monkeypatch):
    _config(monkeypatch, record_cap_tokens=400, index_entries=200)
    messages = [*_seed(), *_calls(60)]
    result = _compact(_host(), messages, use_fork=False)
    assert result.record_tokens <= 400
    assert re.search(r"^- \[~r\?\]–\[~r\?\]: [\d,]+ earlier calls", result.text, re.M)
    assert any("over its cap" in n for n in result.notes)
    _config(monkeypatch, record_cap_tokens=50)
    with pytest.raises(context.ContextTooLarge, match="over its cap of 50"):
        _compact(_host(), messages, use_fork=False)


def test_the_cap_is_measured_at_the_units_own_characters_per_token(monkeypatch):
    """The reading is the text the provider read (each message's words, each call's name and
    arguments, each result's content, the resident tools), never the ledger's form: an assistant
    turn's provider parts repeat its words and count once."""
    _config(monkeypatch)
    host = _host()
    sent = [ModelMessage(role="system", content="S" * 1_000), ModelMessage(role="user", content="T" * 1_000),
            ModelResponse(stop="tool_use", content="x" * 999, tool_calls=[ToolCall(id="a", name="fit")],
                          provider_parts=[{"type": "text", "text": "x" * 999}]),
            ToolResultMessage(results=[ToolResultPart(tool_call_id="a", name="fit", content="z" * 1_000)])]
    # 1,000 + 1,000 + 999 + len("fit{}") + 1,000 + len("[]") (no tools) = 4,006 characters.
    measured = [*sent, ModelResponse(stop="tool_use", usage=ModelUsage(input_tokens=2_003),
                                     tool_calls=[ToolCall(id="m", name="fit")]),
                ToolResultMessage(results=[ToolResultPart(tool_call_id="m", name="fit", content="ok")])]
    assert context._chars_per_token(host, measured, []) == 2.0
    result = _compact(host, measured, use_fork=False)
    assert result.record_tokens == math.ceil(len(result.text) / 2.0)
    # A tool search sums its passes' usage; a reading outside any tokenizer's range: no measurement.
    searched = list(measured)
    searched[-2] = measured[-2].model_copy(update={"provider_parts": [
        {"type": "server_tool_use", "name": "tool_search_tool_regex"}]})
    implausible = list(measured)
    implausible[-2] = measured[-2].model_copy(update={"usage": ModelUsage(input_tokens=40_000)})
    for messages in (searched, implausible):
        assert context._chars_per_token(host, messages, []) is None
    assert _compact(host, implausible, use_fork=False).record_tokens == math.ceil(
        len(result.text) / context.CHARS_PER_TOKEN)
    # Either is passed over for the reading before it.
    for later in (searched[-2:], implausible[-2:]):
        assert context._chars_per_token(host, [*measured, *later], []) == 2.0


def test_the_ledger_thread_folds_older_team_texts_and_keeps_the_humans(monkeypatch):
    """Production's thread comes from the seat's ledger (``Timeline.texts``): the same folding."""
    _config(monkeypatch, recent_team_messages=1)
    line = context.Timeline(texts=[
        {"moment": context.Moment("r1", T0), "sender": "lead", "recipient": "you",
         "words": "first, see {{w:r1#/x}}\n\nand a second paragraph"},
        {"moment": context.Moment("r1", T0 + timedelta(minutes=1)), "sender": "human",
         "recipient": "you", "words": "keep the band"},
        {"moment": context.Moment("r1", T0 + timedelta(minutes=2)), "sender": "you",
         "recipient": "lead", "words": "done, w:r2 holds it"},
        {"moment": context.Moment("r1", T0 + timedelta(minutes=3)), "sender": "lead",
         "recipient": "you", "words": "thanks"}])
    text = _compact(_host(timeline=line), [*_seed(), *_calls(1)], use_fork=False).text
    thread = context._block_text(context.parse_compaction(text)[context.H_THREAD])
    assert "- [r1 @09:00] lead → you: [an earlier text, folded by the runtime; it names w:r1]" in thread
    assert "- [r1 @09:02] you → lead: [an earlier text, folded by the runtime; it names w:r2]" in thread
    assert '- [r1 @09:01] human → you: "keep the band"' in thread and 'lead → you: "thanks"' in thread
    assert "second paragraph" not in thread

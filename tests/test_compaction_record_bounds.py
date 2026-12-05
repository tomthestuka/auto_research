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
import dataclasses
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
    assert entries[0] == ("- 6 earlier calls (r1): not listed; the ones that matter are named in "
                          "your account above")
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
           "- 5 earlier calls (r0): not listed; the ones that matter are named in your account above\n"
           "---- r0 · 2026-12-01 ----\n"
           '- [r0 t6 @08:05] fit {"i": 6} → w:r6 (evidence) · 2,000 characters · ok · keys {chi2}\n'
           '- [r0 t7 @08:06] read_file {"path": "/x"} → no receipt · 9,000 characters · ok; its first '
           "1,500 characters:\n    zzzz\n\n" + context.RESUME_LINE)
    messages = [*_seed(), ModelMessage(role="user", content=old), *_calls(3)]
    entries = [x for x in _calls_block(_compact(_host(), messages, use_fork=False).text)
               if x.startswith("- ")]
    assert entries == [
        "- 8 earlier calls (r0–~r?): not listed; the ones that matter are named in your account above",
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
    assert re.search(r"^- [\d,]+ earlier calls \(~r\?\): not listed; ", result.text, re.M)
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
    # A tool search whose billed usage sums its passes is measured at the adapter's size (C2).
    searched = list(measured)
    searched[-2] = measured[-2].model_copy(update={
        "provider_parts": [{"type": "server_tool_use", "name": "tool_search_tool_regex"}],
        "usage": ModelUsage(input_tokens=40_000), "prompt_tokens": 2_003})
    assert context._chars_per_token(host, searched, []) == 2.0
    # A reading outside any tokenizer's range: no measurement.
    implausible = list(measured)
    implausible[-2] = measured[-2].model_copy(update={"usage": ModelUsage(input_tokens=40_000)})
    assert context._chars_per_token(host, implausible, []) is None
    assert _compact(host, implausible, use_fork=False).record_tokens == math.ceil(
        len(result.text) / context.CHARS_PER_TOKEN)
    # It is passed over for the reading before it.
    assert context._chars_per_token(host, [*measured, *implausible[-2:]], []) == 2.0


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


def test_a_view_receipt_line_names_the_receipt_it_opened(monkeypatch):
    from auto_research.agents import compaction

    _config(monkeypatch)
    host = dataclasses.replace(_host(), opened=compaction.opened_receipt)
    messages = [*_seed(), *_calls(1),
                ModelResponse(tool_calls=[ToolCall(id="v", name="view_receipt", arguments={"handle": "w:r1"}),
                                          ToolCall(id="b", name="view_receipt", arguments={"handle": "nonsense"})]),
                ToolResultMessage(results=[ToolResultPart(tool_call_id="v", name="view_receipt", content="w:r1 …"),
                                           ToolResultPart(tool_call_id="b", name="view_receipt", content="no")])]
    entries = [x for x in _calls_block(_compact(host, messages, use_fork=False).text) if x.startswith("- ")]
    assert entries[-2:] == ["- [~r?] view_receipt → w:r1", "- [~r?] view_receipt → no receipt"]
    # The fork's needed mark goes on the call that made the receipt, not on each view of it.
    forked = dataclasses.replace(host, fork=_Fork({**SECTIONS, "needed": ["w:r1"]}))
    entries = [x for x in _calls_block(_compact(forked, messages).text) if x.startswith("- ")]
    assert entries[0].endswith(context.NEEDED_MARK) and entries[1] == "- [~r?] view_receipt → w:r1"
    # A view that failed opened nothing.
    failed = list(messages)
    failed[-1] = ToolResultMessage(results=[
        ToolResultPart(tool_call_id="v", name="view_receipt", content="no such", is_error=True),
        ToolResultPart(tool_call_id="b", name="view_receipt", content="no")])
    entries = [x for x in _calls_block(_compact(host, failed, use_fork=False).text) if x.startswith("- ")]
    assert entries[-2] == "- [~r?] view_receipt → no receipt"


REPORT = ("[Report from child_a] child_a (analyst) filed its report on your brief (brief/1; receipt "
          "input:r2, version 0a1b), status succeeded:\n{\"summary\": \"The slope is {{w:r1#/slope}}; the "
          "fit was not failed.\"}\n\nThe receipts this report cites are now in your citable scope: cite "
          "them as it does, and open each with view_receipt: w:r1\n\n(message(to=\"child_a\") resumes it "
          "to answer a question.)")
#: As ``units.spawn`` delivers a child that filed nothing.
NO_REPORT = ("[Report from child_b] child_b (analyst) ended without a report on your brief (brief/1). The "
             "runtime's record of it:\n{\"error_type\": \"ReactBudgetExhausted\"}")


def test_a_text_shown_is_one_line_and_its_words_stay_readable(tmp_path, monkeypatch):
    """User ruling 2026-12-02: a report, brief or answer the unit was shown is one line in the record
    (what it is, who sent it, its status, the receipts it cites) and its words are a file the unit
    reads; an older record's word-for-word texts are folded the same way."""
    from types import SimpleNamespace

    from auto_research.agents import compaction

    _config(monkeypatch)
    role = SimpleNamespace(report_dir=tmp_path / "w")
    host = dataclasses.replace(_host(), keep_shown=lambda text, name: compaction.keep_shown(role, text, name))
    old = (f"{context.COMPACTION_HEAD} (compaction 1; forced).]\n\n{context.H_OTHER}\n"
           "- [Brief from lead] fit the soft state\n    with the second model\n\n" + context.RESUME_LINE)
    messages = [*_seed(), ModelMessage(role="user", content=old), *_calls(1),
                ModelMessage(role="user", content=REPORT), ModelMessage(role="user", content=NO_REPORT),
                ModelMessage(role="user", content="[Brief from lead] Your last turn ended without a report; "
                                                  "redo the fit."),
                *_calls(1)]
    events: list[dict] = []
    text = _compact(host, messages, use_fork=False, trace=events.append).text
    assert context.H_OTHER not in text and REPORT not in text and "second model" not in text
    lines = context.parse_compaction(text)[context.H_SHOWN][None].split("\n")
    assert [re.sub(r"its words: \S+", "its words: <file>", x) for x in lines] == [
        "- [~r?] brief from lead: names no receipt; its words: <file>",
        "- [~r?] report from child_a: status succeeded; cites input:r2, w:r1; its words: <file>",
        "- [~r?] report from child_b: status failed (ended without a report); names no receipt; "
        "its words: <file>",
        "- [~r?] brief from lead: names no receipt; its words: <file>"]
    kept = lines[1].rsplit("its words: ", 1)[1]
    assert open(kept).read().rstrip("\n") == REPORT and "/shown/" in kept
    assert open(lines[0].rsplit("its words: ", 1)[1]).read().startswith("[Brief from lead] fit the soft")
    fates = {e["fate"] for e in events if e["side"] == "before" and e["label"] == "a text shown to the unit"}
    assert fates == {"folded to one line by code"}


def test_a_closed_link_is_one_line_and_one_digest_per_paper(monkeypatch):
    _config(monkeypatch)
    links = [{"link": 1, "round": "r1", "tool": "fit_tool", "status": "committed", "commit_sha": "4f2a9c1abcdef0",
              "gate": {"passed": True}, "review": {"approved": True}, "summary": "a long summary"},
             {"link": 2, "round": "r1", "tool": "bad_tool", "status": "abandoned",
              "reason": "The CI pipeline failed three times on the same test. Nothing merged.",
              "gate": {"passed": False, "failing_checks": ["x"]}, "review": {"approved": False}},
             {"link": 3, "round": "r1", "tool": "stopped_tool", "status": "stopped"}]
    # A link a stop ended, carried as a line, then reopened at the resume and committed: one line, the newest.
    old = (f"{context.COMPACTION_HEAD} (compaction 1; forced).]\n\n{context.H_LINKS}\n"
           "- [L1 coding of fit_tool ended uncommitted (stopped): no reason recorded]\n"
           "---- L7 · r0 · old_tool (brief spec7) · ended uncommitted ----\n- [r0 L7] opened\n"
           "- why it ended: the coder stopped. It said more.\n- CI pipeline, last run: failed\n\n"
           f"{context.H_DIGESTS}\n- lib:p1: the old digest\n- lib:p2: kept as it was\n- lib:p3: kept too\n\n"
           + context.RESUME_LINE)
    host = dataclasses.replace(_host(), links=lambda: links)
    fork = _Fork({**SECTIONS, "paper_digests": [{"handle": "lib:p1", "digest": "the new digest"}]})
    text = _compact(dataclasses.replace(host, fork=fork),
                    [*_seed(), ModelMessage(role="user", content=old), *_calls(1)]).text
    blocks = context.parse_compaction(text)
    assert blocks[context.H_LINKS][None].split("\n") == [
        "- [r0 L7 coding of old_tool ended uncommitted: the coder stopped; CI failed]",
        "- [r1 L1 coding of fit_tool finished: committed 4f2a9c1abc; CI passed; co-lead approved]",
        "- [r1 L2 coding of bad_tool ended uncommitted (abandoned): The CI pipeline failed three times on the same test; "
        "CI failed; co-lead requested changes]",
        "- [r1 L3 coding of stopped_tool ended uncommitted (stopped): no reason recorded]"]
    # Link numbers restart each holder turn: the same tool as L1 in two turns stays two lines.
    two = [{"link": 1, "round": "r2", "tool": "fit_x", "status": "committed", "commit_sha": "a" * 10},
           {"link": 1, "round": "r4", "tool": "fit_x", "status": "abandoned", "reason": "It failed."}]
    lines = context.parse_compaction(_compact(dataclasses.replace(_host(), links=lambda: two),
                                              [*_seed(), *_calls(1)], use_fork=False).text)[context.H_LINKS][None]
    assert lines.split("\n") == ["- [r2 L1 coding of fit_x finished: committed aaaaaaaaaa]",
                                  "- [r4 L1 coding of fit_x ended uncommitted (abandoned): It failed]"]
    assert "a long summary" not in text
    assert blocks[context.H_DIGESTS][None].split("\n") == [
        "- lib:p2: kept as it was", "- lib:p3: kept too", "- lib:p1: the new digest"]


def test_texts_shown_and_closed_links_past_fifty_fold_into_a_count_line(monkeypatch):
    """User ruling 2026-12-02: the record lists the newest 50 texts shown and the newest 50 closed coding
    links one line each; older ones fold into one count line (merged with a carried one)."""
    _config(monkeypatch)
    keep = CompactionConfig(enabled=True).texts_lines
    reports = [ModelMessage(role="user", content=f"[Report from c{i}] c{i} (analyst) filed its report on your "
                            f"brief (brief/1), status succeeded:\n{{}}") for i in range(keep + 3)]
    links = [{"link": i, "round": "r1", "tool": f"t{i}", "status": "committed", "commit_sha": "0" * 10}
             for i in range(1, keep + 3)]
    host = dataclasses.replace(_host(), links=lambda: links)
    text = _compact(host, [*_seed(), *reports, *_calls(1)], use_fork=False).text
    blocks = context.parse_compaction(text)
    shown = blocks[context.H_SHOWN][None].split("\n")
    assert shown[0] == ("- 3 earlier texts you were shown (~r?): not listed; the words of each kept as a "
                        "file stay under shown/") and len(shown) == keep + 1
    assert "report from c3:" in shown[1] and "report from c52:" in shown[-1]
    closed = blocks[context.H_LINKS][None].split("\n")
    assert closed[0] == ("- 2 earlier coding links: not listed; the ones that matter are named in your "
                         "account above") and len(closed) == keep + 1 and "[r1 L3 coding of t3 " in closed[1]
    # Carried, with two more texts: one count line, the counts merged.
    more = [ModelMessage(role="user", content=f"[Report from d{i}] d{i} (analyst) filed its report on your "
                         f"brief (brief/1), status failed:\n{{}}") for i in range(2)]
    again = _compact(host, [*_seed(), ModelMessage(role="user", content=text), *more, *_calls(1)],
                     use_fork=False).text
    blocks = context.parse_compaction(again)
    shown = blocks[context.H_SHOWN][None].split("\n")
    assert shown[0].startswith("- 5 earlier texts you were shown (~r?): not listed;") and len(shown) == keep + 1
    # The links come again from the unit's ledger, the whole session: counted once, never re-folded.
    assert blocks[context.H_LINKS][None].split("\n")[0].startswith("- 2 earlier coding links: not listed;")
    assert "report from d1: status failed;" in shown[-1]

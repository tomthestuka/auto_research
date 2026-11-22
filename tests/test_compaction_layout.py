"""The compaction record's layout and what it rests on (Phase 3 step 1, B5c; user rulings 2026-11-20).

Through production entry points: a seat's own loop (its turn starts record their place), the lead's
real coding cycle (``tests.test_chain_advance``: real authoring sessions, CI-pipeline and co-lead
seams, real commits), the report surface's executors, and ``harness.context.compact`` over a lead
seated as the runtime seats it. Faked only: the provider networks beneath a real ``ModelHandle``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path

from auto_research.agents import compaction, history
from auto_research.agents.roles import AnalystLeadAgent
from auto_research.harness import context
from auto_research.models.types import (
    ModelHandle,
    ModelMessage,
    ModelResponse,
    RoleModelConfig,
    ToolCall,
    ToolResultMessage,
    ToolResultPart,
)
from auto_research.monitor import RunMonitor
from tests.test_compaction_classes import END, KEY, _config, _fit, _fork, _Seat


def _rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


# ── prerequisite 1: where each turn sits, on its turn start ─────────────────────────────────


def test_each_turn_start_records_its_pass_round_seat_turn_and_zone(tmp_path, monkeypatch):
    _config(monkeypatch)
    seat = _Seat(tmp_path, [END, END])
    record = seat.monitor.record
    # The graph opens the analysts' pass, then the lead sends them back for a second round.
    asyncio.run(record("analysts", "analyst.consensus.start", level=5, summary="s"))
    seat.turn()
    asyncio.run(record("analysts", "analyst.lead.convergence", level=5, summary="s"))
    seat.turn()
    starts = [r["data"]["history"] for r in _rows(seat.monitor.jsonl_path)
              if r["event"].endswith(".turn_start")]
    assert [(s["pass"], s["round"], s["seat_turn"], s["resume_of"]) for s in starts] == [
        (1, 1, 1, None), (1, 2, 2, None)]
    assert all(s["tz"] and re.fullmatch(r"[+-]\d{4}", s["utc_offset"]) for s in starts)
    places, now = history.turn_places(seat.monitor.jsonl_path, KEY)
    assert [history.place_label(p) for p in places.values()] == ["r1.1", "r1.2"]
    assert now["seat_turn"] == 3


def test_an_older_ledger_infers_each_turns_place_and_marks_it():
    rows = [
        {"sequence": 1, "event": "reviewer.review.start", "actor": "reviewer", "data": {}},
        {"sequence": 2, "event": "reviewer.review.turn_start", "actor": "reviewer",
         "data": {"history": {"part": "turn_start", "turn": "a"}}},
        {"sequence": 3, "event": "reviewer.review.start", "actor": "reviewer", "data": {}},
        {"sequence": 4, "event": "reviewer.review.turn_start", "actor": "reviewer",
         "data": {"history": {"part": "turn_start", "turn": "b"}}},
        {"sequence": 5, "event": "reviewer.resume.turn_start", "actor": "reviewer",
         "data": {"history": {"part": "turn_start", "turn": "c", "base": {"through": "b"}}}},
    ]
    places, _ = history.turn_places(rows, "reviewer")
    assert [history.place_label(places[t]) for t in "abc"] == ["~r1", "~r2", "~r2"]
    assert places["c"]["resume_of"] == "b"
    # A replay reads the ledger as it stood at its point: a later row is never read.
    bounded, _ = history.turn_places(rows, "reviewer", until=2)
    assert list(bounded) == ["a"]


def test_a_replay_bound_keeps_every_ledger_read_at_its_point(tmp_path):
    """The replay leak (a record naming a later commit): every reader the compaction uses takes
    ``until``, the last row of the point."""
    path = tmp_path / "monitor.jsonl"
    rows = [
        {"sequence": 1, "run_id": "r", "event": "analyst.lead.chain_state", "actor": "analyst_lead",
         "data": {"lines": ["brief spec1: committed aaaa"]}},
        {"sequence": 2, "run_id": "r", "event": "analyst.lead.chain_state", "actor": "analyst_lead",
         "data": {"lines": ["brief spec2: committed bbbb"]}},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert history.chain_states(path, "analyst_lead") == ["brief spec1: committed aaaa",
                                                          "brief spec2: committed bbbb"]
    assert history.chain_states(path, "analyst_lead", until=1) == ["brief spec1: committed aaaa"]


# ── prerequisite 1: every coding link named on its rows; the closed links' records ──────────


def test_every_coding_row_names_its_link_and_the_record_restates_each_closed_link(
        tmp_path, monkeypatch):
    from tests.test_chain_advance import CHAIN, FINISH, SUBMIT, _cycle

    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=3)
    outcome, model, built, queries, reviews, repo, store = _cycle(
        tmp_path, monkeypatch, [[CHAIN], [SUBMIT], [SUBMIT], *FINISH], verdicts=[True, True],
        monitor=monitor, seat=True)
    assert [r.status for r in outcome.authored] == ["committed", "committed"]
    rows = _rows(monitor.jsonl_path)
    starts = [r["data"] for r in rows if r["event"] == "coder.session_start"]
    assert [(d["link"], d["brief_id"]) for d in starts] == [(1, "spec1"), (2, "spec2")]
    assert [r["data"]["link"] for r in rows if r["event"] == "gate.result"] == [1, 2]
    # The lead's calls that drive the chain name their link on their result line.
    driving = [(r["data"]["tool"], r["data"].get("link"), r["data"].get("brief_id"))
               for r in rows if r["event"].endswith(".tool_result") and r["actor"] == "analyst_lead"
               and r["data"]["tool"] in ("author_chain", "submit_for_review")]
    assert driving == [("author_chain", 1, "spec1"), ("submit_for_review", 1, "spec1"),
                       ("submit_for_review", 2, "spec2")]
    # Each closed link's record, by code beside the lead's own summary.
    records = [r["data"] for r in rows if r["event"] == "analyst.tool.link_record"]
    assert [(d["link"], d["status"], d["gate"]["passed"]) for d in records] == [
        (1, "committed", True), (2, "committed", True)]
    lead = model.lead
    links = compaction.seat_links(lead)
    assert [(k["link"], k["status"], k["inferred"]) for k in links] == [
        (1, "committed", False), (2, "committed", False)]
    assert all(k["summary"] == "It built the thing and the reviewer agreed." for k in links)

    host = compaction.context_host(lead)
    result = asyncio.run(context.compact(host, list(model.last_messages)[:-1], task_index=None,
                                         definitions=[], reason="turn boundary", number=1,
                                         keep_task=False, use_fork=False))
    blocks = context.parse_compaction(result.text)
    heads = [h for h in blocks[context.H_LINKS] if h and h.startswith("---- L")]
    assert [h.split(" · ")[0] for h in heads] == ["---- L1", "---- L2"]
    first = blocks[context.H_LINKS][heads[0]]
    assert "CI pipeline, last run: passed" in first and "co-lead, last verdict: approved" in first
    assert "your summary of the link: It built the thing" in first
    milestones = blocks[context.H_MILESTONES][None]
    assert re.search(r"\[r1(\.1)? L1 @\d\d:\d\d\] coding link 1 committed [0-9a-f]{10} \(tool_0\)",
                     milestones)
    # Everything the coding pipeline answered folds into its link: no stub, no thread line.
    calls = context._block_text(blocks.get(context.H_CALLS))
    assert "submit_for_review" not in calls and "author_chain" not in calls


# ── the open link: a fork of that link's conversation only ──────────────────────────────────


class _LeadNetwork:
    """The lead's provider network: its compaction fork and its open link's fork, by schema."""

    def __init__(self):
        self.calls: list[tuple[list, dict]] = []

    async def call(self, messages, config, **kwargs):
        self.calls.append((list(messages), kwargs))
        if getattr(kwargs.get("schema"), "__name__", "") == "LinkSummary":
            return ModelResponse(parsed={"analysis": "a", "summary": (
                "The coder wrote the loader and is fixing the failing test the pipeline named.")})
        return ModelResponse(parsed={
            "analysis": "a", "done": "Briefed the loader.", "open_items": "The open link.",
            "current_work": "Waiting on the coder.", "next_steps": "Submit.",
            "trajectory": "Because the toolkit lacked a loader [r1 L1 @00:00], therefore a brief.",
            "needed": [], "paper_digests": []})


def _open_link_point(tmp_path, monkeypatch, script, verdicts):
    """A real lead cycle (two links: the first commits and is cut, the second opens), replayed at
    the call after the lead's look while the second link is open: the lead as the replay seats it
    (its ledger read up to that call, no chain driver), its conversation as that call was sent."""
    from tests.test_chain_advance import _cycle

    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=3)
    outcome, model, *_ = _cycle(tmp_path, monkeypatch, script, verdicts, monitor=monitor, seat=True)
    lead, path = model.lead, monitor.jsonl_path
    (turn,) = history.turns_for(path, "analyst_lead").values()
    model_rows = [r for r in _rows(path) if r["actor"] == "analyst_lead"
                  and (r["data"].get("history") or {}).get("part") == "model"]
    k = next(i for i, call in enumerate(turn.calls) if any(
        isinstance(m, ToolResultMessage) and any(p.name == "list_dir" for p in m.results)
        for m in call.messages))
    lead._ledger_source, lead._ledger_until = path, model_rows[k]["sequence"] - 1
    lead._chain_driver = None
    network = _LeadNetwork()
    lead.model = ModelHandle(role="analyst_lead", provider=network, config=RoleModelConfig(
        name="m", provider="deepseek", model="deepseek-flash", context_tokens=100_000))
    return lead, context._complete(turn.calls[k].messages), network


def _assert_the_open_link_is_forked_from_its_own_start(lead, messages, network):
    (link,) = [k for k in compaction.seat_links(lead) if k["status"] == "open"]
    assert (link["link"], link["tool"]) == (2, "tool_1")
    # The link opened inside the submit that closed link 1, which the cut removed: its
    # conversation starts after the rewritten answer of the chain's opening call.
    chain_answer = max(i for i, m in enumerate(messages) if isinstance(m, ToolResultMessage)
                       and any(p.name == "author_chain" for p in m.results))
    assert compaction._link_start(lead, messages, link) == chain_answer + 1
    result = asyncio.run(context.compact(compaction.context_host(lead), messages, task_index=None,
                                         definitions=[], reason="replay", number=1))
    (read,) = [m for m, k in network.calls if k["schema"] is compaction.LinkSummary]
    assert "coding link 2 on 'tool_1'" in read[1].content
    assert [history.encode_message(m) for m in read[2:-1]] == [
        history.encode_message(m) for m in context.strip_thinking(messages[chain_answer + 1:])]
    blocks = context.parse_compaction(result.text)
    (head,) = [h for h in blocks[context.H_LINKS] if h and h.startswith("---- L2")]
    assert head.endswith("· open ----")
    assert "where it stands (a fork of this link's conversation): The coder wrote the loader" in (
        blocks[context.H_LINKS][head])
    (closed,) = [h for h in blocks[context.H_LINKS] if h and h.startswith("---- L1")]
    assert "committed" in closed
    return result


def test_an_open_link_with_no_submission_yet_is_written_by_a_fork_of_its_own_conversation(
        tmp_path, monkeypatch):
    from tests.test_chain_advance import CHAIN, FINISH, SUBMIT

    look = ("list_dir", {"path": str(tmp_path)})
    lead, messages, network = _open_link_point(
        tmp_path, monkeypatch, [[CHAIN], [SUBMIT], [look], *FINISH], verdicts=[True])
    _assert_the_open_link_is_forked_from_its_own_start(lead, messages, network)


def test_an_open_link_after_a_rejected_submission_is_written_by_a_fork_of_its_own_conversation(
        tmp_path, monkeypatch):
    from tests.test_chain_advance import CHAIN, FINISH, SUBMIT

    look = ("list_dir", {"path": str(tmp_path)})
    lead, messages, network = _open_link_point(
        tmp_path, monkeypatch, [[CHAIN], [SUBMIT], [SUBMIT], [look], *FINISH], verdicts=[True, False])
    result = _assert_the_open_link_is_forked_from_its_own_start(lead, messages, network)
    # The rejected submission folds into the open link's record, never a stub.
    assert "submit_for_review" not in context._block_text(
        context.parse_compaction(result.text).get(context.H_CALLS))


def test_a_link_without_a_record_of_its_close_ended_with_its_turn_and_a_stop_writes_one(tmp_path):
    """A link still open when a later lead turn starts is read as ended with that turn (an older
    ledger); a link the run's stop ended carries its record, outcome stopped: neither is forked."""
    path = tmp_path / "monitor.jsonl"
    start = lambda seq, turn: {"sequence": seq, "run_id": "r", "actor": "analyst_lead",
                               "event": "analyst_lead.run_cycle.turn_start", "created_at": "2026-11-05T10:00:00+00:00",
                               "data": {"history": {"part": "turn_start", "turn": turn, "pass": 1,
                                                    "round": 1, "seat_turn": 1}}}
    opened = lambda seq, n: {"sequence": seq, "run_id": "r", "actor": "coder",
                             "event": "coder.session_start", "created_at": "2026-11-05T10:01:00+00:00",
                             "data": {"tool": f"tool_{n}", "link": n, "brief_id": f"spec{n}"}}
    rows = [start(1, "a"), opened(2, 1), start(3, "b"), opened(4, 1),
            {"sequence": 5, "run_id": "r", "actor": "analyst_lead", "event": "analyst.tool.link_record",
             "created_at": "2026-11-05T10:02:00+00:00",
             "data": {"link": 1, "status": "stopped", "reason": "the run was stopped"}}]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    lead = AnalystLeadAgent(model=None, prompt="lead", monitor=None)
    lead.agent_key, lead._ledger_source = "analyst_lead", path
    first, second = compaction.seat_links(lead)
    assert first["status"] == "ended with its turn" and first["inferred"]
    assert second["status"] == "stopped" and second["closed"] is not None
    # Read at a point before the stop's record, the second link is still open (the bound holds).
    lead._ledger_until = 4
    assert [k["status"] for k in compaction.seat_links(lead)] == ["ended with its turn", "open"]


def test_a_link_the_runs_stop_ended_writes_its_record_and_reads_as_closed(tmp_path, monkeypatch):
    from auto_research.run_control import RunControl
    from tests.test_chain_advance import CHAIN, FINISH, _cycle

    control = RunControl()
    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=3)

    def stop_during_the_link(lead, model):
        real, calls = model.call, [0]

        async def call(messages, **kwargs):
            calls[0] += 1
            if calls[0] == 2:  # the link is open: the human stops the run
                control.request_stop("human stop", by="human")
            return await real(messages, **kwargs)
        model.call = call

    look = ("list_dir", {"path": str(tmp_path)})
    outcome, model, *_ = _cycle(tmp_path, monkeypatch, [[CHAIN], [look], *FINISH], verdicts=[],
                                monitor=monitor, run_control=control, setup=stop_during_the_link)
    (record,) = [r["data"] for r in _rows(monitor.jsonl_path) if r["event"] == "analyst.tool.link_record"]
    assert (record["link"], record["brief_id"], record["status"]) == (1, "spec1", "stopped")
    model.lead._ledger_source = monitor.jsonl_path
    assert [k["status"] for k in compaction.seat_links(model.lead)] == ["stopped"]


# ── a forced compaction while a coding link is open (user ruling 2026-11-20) ────────────────


def test_a_forced_compaction_runs_mid_link_and_the_links_cuts_still_find_their_span(
        tmp_path, monkeypatch):
    """Through the lead's real cycle: link 1 is open when the lead's prompt nears its window, so a
    forced compaction runs (no hold); the open link is written by a fork of its own conversation.
    Link 1 then commits: its cut keeps the record and replaces what followed it with the outcome.
    Link 2 opens, runs and commits: its cut finds the same anchor and stacks both outcomes."""
    from auto_research.models import ModelResponse
    from tests.test_chain_advance import CHAIN, FINISH, SUBMIT, _cycle
    from tests.test_chain_state_pin import SECTIONS

    _config(monkeypatch, cache_ttl_s={"default": 3600.0})
    look = ("list_dir", {"path": str(tmp_path)})
    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=3)
    link_forks: list = []

    def near_the_window(lead, model):
        model.config = RoleModelConfig(name="m", provider="deepseek", model="deepseek-flash",
                                       context_tokens=100_000)
        real = model.call

        async def call(messages, **kwargs):
            schema = kwargs.get("schema")
            if schema is compaction.LinkSummary:
                link_forks.append(list(messages))
                return ModelResponse(parsed={"analysis": "a", "summary": "The coder is writing tool_0."})
            if schema is not None:
                return ModelResponse(parsed=dict(SECTIONS))
            looked = [m for m in messages if isinstance(m, ToolResultMessage)
                      and any(p.name == "list_dir" for p in m.results)]
            compacted = any(context.is_compaction_message(m) for m in messages)
            model.prompt_tokens = 95_000 if looked and not compacted else None
            return await real(messages, **kwargs)
        model.call = call

    outcome, model, *_ = _cycle(tmp_path, monkeypatch, [[CHAIN], [look], [look], [SUBMIT], [look],
                                                        [SUBMIT], *FINISH],
                                verdicts=[True, True], monitor=monitor, seat=True,
                                setup=near_the_window)
    assert [r.status for r in outcome.authored] == ["committed", "committed"]
    rows = _rows(monitor.jsonl_path)
    (event,) = [r["data"] for r in rows if r["event"].endswith(".run_cycle.compaction")]
    assert event["trigger"] == "forced"
    # The open link was written by a fork of its own conversation, into the record.
    (fork,) = link_forks
    assert "coding link 1 on 'tool_0'" in fork[1].content
    record = event["history"]["message"]
    blocks = context.parse_compaction(record)
    (head,) = [h for h in blocks[context.H_LINKS] if h and h.startswith("---- L1")]
    assert head.endswith("· open ----") and "The coder is writing tool_0." in blocks[context.H_LINKS][head]
    # Each later call: system, task, the record, then — after each cut — one outcome message.
    outcomes = [[m.content for m in sent if isinstance(m, ModelMessage)
                 and str(m.content).startswith(compaction.LINK_OUTCOME_HEAD)] for sent in model.sent]
    with_outcome = [(sent, texts) for sent, texts in zip(model.sent, outcomes) if texts]
    first_sent, (first_text,) = with_outcome[0]
    assert "You dispatched tool_0." in first_text and "You dispatched tool_1" not in first_text
    i = next(k for k, m in enumerate(first_sent) if context.is_compaction_message(m))
    assert first_sent[i + 1].content == first_text, "the outcome follows the record at once"
    last_sent, (last_text,) = with_outcome[-1]
    assert last_text.index("You dispatched tool_0.") < last_text.index("You dispatched tool_1.")
    # After the second cut nothing of either link's conversation remains after the record.
    i = next(k for k, m in enumerate(last_sent) if context.is_compaction_message(m))
    assert isinstance(last_sent[i + 1], ModelMessage) and last_sent[i + 1].content == last_text
    assert not any(isinstance(m, ToolResultMessage) and any(p.name == "submit_for_review" for p in m.results)
                   for m in last_sent)
    # The ledger rebuild replays every rewrite: each call's input is what was sent.
    (turn,) = history.turns_for(monitor.jsonl_path, "analyst_lead").values()
    assert [[history.encode_message(m) for m in c.messages] for c in turn.calls] == [
        [history.encode_message(m) for m in sent] for sent in model.sent]


def test_three_compactions_across_two_links_carry_each_links_standing(tmp_path, monkeypatch):
    """Through the lead's real cycle, three forced compactions: two while link 1 is open (the
    second fork reads where link 1 stood at the first), one while link 2 is open after link 1's
    cut (its fork reads link 2's own conversation, never link 1's outcome); the ledger rebuild
    equals what was sent at every call."""
    from auto_research.models import ModelResponse
    from tests.test_chain_advance import CHAIN, FINISH, SUBMIT, _cycle
    from tests.test_chain_state_pin import SECTIONS

    _config(monkeypatch, cache_ttl_s={"default": 3600.0})
    look = ("list_dir", {"path": str(tmp_path)})
    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=3)
    link_forks: list = []

    def near_the_window(lead, model):
        model.config = RoleModelConfig(name="m", provider="deepseek", model="deepseek-flash",
                                       context_tokens=100_000)
        real = model.call

        async def call(messages, **kwargs):
            schema = kwargs.get("schema")
            if schema is compaction.LinkSummary:
                link_forks.append(list(messages))
                return ModelResponse(parsed={"analysis": "a", "summary": f"FORK{len(link_forks)} summary."})
            if schema is not None:
                return ModelResponse(parsed=dict(SECTIONS))
            last = max([k for k, m in enumerate(messages) if context.is_compaction_message(m)], default=-1)
            looked = [m for m in messages[last + 1:] if isinstance(m, ToolResultMessage)
                      and any(p.name == "list_dir" for p in m.results)]
            model.prompt_tokens = 95_000 if looked else None
            return await real(messages, **kwargs)
        model.call = call

    outcome, model, *_ = _cycle(
        tmp_path, monkeypatch,
        [[CHAIN], [look], [look], [look], [look], [SUBMIT], [look], [look], [SUBMIT], *FINISH],
        verdicts=[True, True], monitor=monitor, seat=True, setup=near_the_window)
    assert [r.status for r in outcome.authored] == ["committed", "committed"]
    rows = _rows(monitor.jsonl_path)
    assert [r["data"]["trigger"] for r in rows if r["event"].endswith(".run_cycle.compaction")] == [
        "forced"] * 3
    first, second, third = link_forks
    assert "coding link 1 on 'tool_0'" in first[1].content and "Where it stood" not in first[1].content
    assert "Where it stood at the last compaction" in second[1].content
    assert "---- L1 · " in second[1].content and "FORK1 summary." in second[1].content
    assert "coding link 2 on 'tool_1'" in third[1].content
    assert not any(isinstance(m, ModelMessage) and str(m.content).startswith(compaction.LINK_OUTCOME_HEAD)
                   for m in third), "link 2's fork reads its own conversation only"
    (turn,) = history.turns_for(monitor.jsonl_path, "analyst_lead").values()
    assert [[history.encode_message(m) for m in c.messages] for c in turn.calls] == [
        [history.encode_message(m) for m in sent] for sent in model.sent]


def test_an_open_links_fork_reads_an_oversize_result_as_its_stub(tmp_path, monkeypatch):
    """The open link's fork reads within the window (``fork_view``): a result past the forced line
    inside the link's conversation is read as its stub, and the fork still answers."""
    from auto_research.models.types import ToolCall as Call
    from tests.test_chain_advance import CHAIN, FINISH, SUBMIT

    look = ("list_dir", {"path": str(tmp_path)})
    lead, messages, network = _open_link_point(
        tmp_path, monkeypatch, [[CHAIN], [SUBMIT], [look], *FINISH], verdicts=[True])
    huge = "row " * 150_000  # ~600k characters: far past a 100k-token window's line
    messages = [*messages, ModelResponse(tool_calls=[Call(id="big", name="read_file", arguments={"path": "x"})]),
                ToolResultMessage(results=[ToolResultPart(tool_call_id="big", name="read_file", content=huge)])]
    (link,) = [k for k in compaction.seat_links(lead) if k["status"] == "open"]
    summary = asyncio.run(compaction.open_link_record(lead, messages, [], link))
    assert summary and summary.startswith("The coder wrote the loader")
    (read,) = [m for m, k in network.calls if k["schema"] is compaction.LinkSummary]
    contents = [p.content for m in read if isinstance(m, ToolResultMessage) for p in m.results]
    assert huge not in contents and any(c.startswith("[Replaced by its stub") for c in contents)


# ── the conversation with the human, from the ledger, through a cut coding span ─────────────


def test_the_human_exchange_inside_a_cut_span_reaches_the_thread_tagged(tmp_path, monkeypatch):
    """The lead asks the human and reads the ruling while link 1 runs; the cut folds that span into
    the chain's rewritten answer. The record's thread and Pinned still hold both texts, word for
    word and tagged, recovered from the ledger rather than from the restatement."""
    from tests.test_chain_state_pin import ASK, QUESTION, RULING, WAIT, _lead_cycle
    from tests.test_chain_advance import CHAIN, FINISH, SUBMIT

    outcome, model, built, queries, reviews, repo, store, monitor = _lead_cycle(
        tmp_path, monkeypatch, [[CHAIN], ASK, WAIT, [SUBMIT], [SUBMIT], *FINISH])
    lead = model.lead
    (turn,) = history.turns_for(monitor.jsonl_path, "analyst_lead").values()
    result = asyncio.run(context.compact(compaction.context_host(lead), context._complete(turn.messages),
                                         task_index=None, definitions=[], reason="turn boundary",
                                         number=1, keep_task=False, use_fork=False))
    blocks = context.parse_compaction(result.text)
    thread = context._block_text(blocks[context.H_THREAD])
    assert re.search(r"- \[r1 @\d\d:\d\d\] you → human: \"" + re.escape(QUESTION), thread)
    assert re.search(r"- \[r1 @\d\d:\d\d\] human → you: \"" + re.escape(RULING), thread)
    assert "[~r?]" not in thread and "(Answer the sender" not in thread
    assert re.search(r"- \[r1 @\d\d:\d\d\] human → you: \"" + re.escape(RULING),
                     blocks[context.H_PINNED][context.S_RULINGS])
    assert re.search(r"\[r1 @\d\d:\d\d\] the human ruled", blocks[context.H_MILESTONES][None])

    # Every ledger reader holds a replay's bound: read up to the question, the ruling is not there.
    rows = _rows(monitor.jsonl_path)
    asked = next(r["sequence"] for r in rows if r["event"] == "channel.message"
                 and r["data"].get("to") == "human")
    assert history.human_exchange(monitor.jsonl_path, "analyst_lead", until=asked) == [("to", QUESTION)]
    lead._ledger_source, lead._ledger_until = monitor.jsonl_path, asked
    line = compaction.seat_timeline(lead)
    assert [t["words"] for t in line.texts] == [], "the question's delivery is answered after it"
    assert all(m.at <= line.now.at for m in line.calls.values())
    assert [k["status"] for k in compaction.seat_links(lead)] == ["open"]


def test_quoted_texts_keep_their_handles_lose_the_runtimes_guidance_and_the_coder_folds_away(
        tmp_path, monkeypatch):
    _config(monkeypatch)
    seat = _Seat(tmp_path, [_fit(0, 85_000), _fork(), END])
    control = seat.worker.run_control
    control.add_steer(KEY, "use the hard state only", sender="human", kind="steer", handles=("input:h2",))
    control.add_steer(KEY, "which band?", sender="analyst_lead", kind="message", handles=("analyst_lead:r4",))
    control.add_steer(KEY, "the loader is written", sender="coder", kind="message")
    seat.turn()
    after = next(m for m, _ in seat.provider.turns() if any(context.is_compaction_message(x) for x in m))
    (text,) = [m.content for m in after if context.is_compaction_message(m)]
    blocks = context.parse_compaction(text)
    thread = context._block_text(blocks[context.H_THREAD])
    for named in ("input:h2", "analyst_lead:r4"):
        assert f"Receipts this text names (open each with view_receipt): {named}" in thread
    assert "input:h2" in blocks[context.H_PINNED][context.S_RULINGS]
    assert "(From the human" not in text and "(Answer the sender" not in text
    assert "the loader is written" not in text and "Answer it with message(" not in text


def test_a_text_shown_twice_takes_the_showing_before_it_and_tags_have_one_shape():
    from datetime import UTC, datetime

    first, second = (context.Moment("r1", datetime(2026, 11, 5, 9, tzinfo=UTC)),
                     context.Moment("r2", datetime(2026, 11, 5, 15, tzinfo=UTC)))
    line = context.Timeline(users=[("go on", first), ("go on", second)])
    assert line.user("go on", datetime(2026, 11, 5, 16, tzinfo=UTC)) is second
    line = context.Timeline(users=[("go on", first), ("go on", second)])
    assert line.user("go on", datetime(2026, 11, 5, 10, tzinfo=UTC)) is first, (
        "a later showing is never taken for an earlier text")
    assert context.TAG_PATTERN.fullmatch("[r2.1 t3 L1 @14:05]") and context.TAG_PATTERN.fullmatch("[~r?]")
    assert not context.TAG_PATTERN.fullmatch("[reviewer note @14:05]")


def test_the_replay_reads_every_ledger_at_its_point(tmp_path, monkeypatch):
    """The replay's point wiring (``at_point``): the role's exchange, its earlier chain lines and
    its ledger bound come from the rows up to the point only."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tmp_scripts"))
    import compaction_replay as cr

    run = tmp_path / "ledgers" / "run1"
    run.mkdir(parents=True)
    rows = [
        {"sequence": 1, "run_id": "r", "event": "channel.message", "actor": "analyst_lead",
         "data": {"from": "analyst_lead", "to": "human", "text": "early question"}},
        {"sequence": 2, "run_id": "r", "event": "analyst.lead.chain_state", "actor": "analyst_lead",
         "data": {"lines": ["brief spec1: committed aaaa"]}},
        {"sequence": 3, "run_id": "r", "event": "channel.message", "actor": "analyst_lead",
         "data": {"from": "analyst_lead", "to": "human", "text": "later question"}},
        {"sequence": 4, "run_id": "r", "event": "analyst.lead.chain_state", "actor": "analyst_lead",
         "data": {"lines": ["brief spec2: committed bbbb"]}},
    ]
    (run / "monitor.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(cr, "LEDGERS", tmp_path / "ledgers")
    lead = AnalystLeadAgent(model=None, prompt="lead", monitor=None)
    point = cr.Point("run1", "analyst_lead", "in turn", "test", "t", 0, until=2)
    cr.at_point(point, lead)
    assert lead._ledger_until == 2
    assert lead._human_exchange == [("to", "early question")]
    assert lead._earlier_chain == ["brief spec1: committed aaaa"]


# ── prerequisite 2: the report copies the seat reads with read_file ─────────────────────────


REPORT = "# summary\nthe fit holds\n# status\nsucceeded\n# findings\n- the slope is steep\n# figures\n"


def _report_seat(tmp_path, script):
    seat = _Seat(tmp_path, script)
    seat.worker.report_dir = tmp_path / "runs" / "run1" / KEY
    seat.worker.report_dir.mkdir(parents=True)
    seat.tools.report_workspace = seat.worker._make_report_workspace([])
    return seat


def test_every_write_leaves_a_plain_text_copy_the_seat_reads_and_the_record_names(
        tmp_path, monkeypatch):
    _config(monkeypatch)
    write = ModelResponse(stop="tool_use", tool_calls=[ToolCall(
        id="w", name="write_report", arguments={"content": REPORT})])
    seen: list[str] = []

    def fork(messages, kwargs):  # the copy as it stands when the compaction runs
        record = seat.tools.report_workspace.report_path
        seen.append((seat.worker.report_dir / "reports" / f"{record.stem}.txt").read_text())
        return _fork()(messages, kwargs)

    seat = _report_seat(tmp_path, [write, _fit(0, 85_000), fork, END])
    seat.turn()
    folder = seat.worker.report_dir / "reports"
    record = seat.tools.report_workspace.report_path
    assert "ledgers" in record.parts, "the JSONL record stays beside the ledger, out of reach"
    copy = folder / f"{record.stem}.txt"
    assert "the slope is steep" in seen[0] and "a draft" in seen[0].split("\n")[0]
    after = next(m for m, _ in seat.provider.turns() if any(context.is_compaction_message(x) for x in m))
    (text,) = [m.content for m in after if context.is_compaction_message(m)]
    assert f"plain-text files under {folder}; read_file opens each." in text
    assert "the slope is steep" not in text, "no draft block: the copy holds it"
    # The turn's end rewrites the copy as filed.
    assert "filed and locked by turn_end" in copy.read_text().split("\n")[0]


def test_a_link_planted_where_the_copies_go_is_left_as_it_is(tmp_path, monkeypatch):
    from auto_research.guard.report import write_report_copies

    _config(monkeypatch)
    write = ModelResponse(stop="tool_use", tool_calls=[ToolCall(
        id="w", name="write_report", arguments={"content": REPORT})])
    seat = _report_seat(tmp_path, [write, END])
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, seat.worker.report_dir / "reports")
    seat.turn()
    assert list(outside.iterdir()) == [], "nothing is written through the link"
    assert write_report_copies(seat.tools) is None

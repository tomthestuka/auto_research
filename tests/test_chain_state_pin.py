"""C4: every cut keeps what code knows — the seat's exchange with the human, word for word, and the
lead's chain — and the summariser never writes it.

Run polevo-20261104 lost two human rulings, a committed link and a saved patch to the lead's
coding-span cut (``_ChainDriver.apply_cut``), whose only record of them was a summariser's
paraphrase. Driven through the lead's real cycle (``tests/test_chain_advance.py``'s wiring, the
run's real channel with a scripted human) and a worker's real loop at a segment boundary
(``tests/test_compaction_classes.py``'s seat; B5b: the compaction is the seat's own fork, and
code restates the exchange and the chain in the compaction record).
"""

from __future__ import annotations

import asyncio

from auto_research.agents import history
from auto_research.agents.roles import AnalystLeadAgent, AnalystWorkerAgent
from auto_research.models import ModelMessage
from auto_research.monitor import RunMonitor
from auto_research.run_control import RunControl
from auto_research.schemas import HumanResponse
from tests.test_chain_advance import CHAIN, FINISH, SUBMIT, _cycle, _link
from tests.test_compaction_classes import KEY, PEER, _config, _fit, _fork, _Seat, END  # noqa: F401

QUESTION = "A pointing has no _rej event file. Should it be dropped from the study?"
RULING = "When no _rej is found, run the reduction first."
NUDGE = "The human's texts are direction for your work: follow each as the ruling it is"


async def _human(query):
    return HumanResponse(query_id=query.id, answer=RULING)


def _texts(messages):
    out = []
    for m in messages:
        out.append(str(getattr(m, "content", "") or ""))
        out.extend(str(p.content) for p in getattr(m, "results", None) or ())
    return out


def _lead_cycle(tmp_path, monkeypatch, script, **kw):
    control = RunControl()
    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl")
    result = _cycle(tmp_path, monkeypatch, script, verdicts=[True, True], monitor=monitor,
                    run_control=control, seat=True, human=_human, **kw)
    return (*result, monitor)


ASK = [("message", {"to": "human", "text": QUESTION})]
WAIT = [("wait_for_reply", {"timeout_s": 5})]


def test_the_coding_span_cut_restates_the_exchange_and_the_chain(tmp_path, monkeypatch):
    """The human's ruling arrives while link 1 runs; when link 1 commits, its span is cut, and
    the answer that replaces it carries the question and the ruling word for word, labelled as
    direction, and each brief's state — as the ledger's rebuild of the turn does."""
    outcome, model, built, queries, reviews, repo, store, monitor = _lead_cycle(
        tmp_path, monkeypatch, [[CHAIN], ASK, WAIT, [SUBMIT], [SUBMIT], *FINISH],
    )
    assert model.lead.human_exchange == [("to", QUESTION), ("from", RULING)]
    after_cut = _texts(model.seen and model.last_messages)
    (restated,) = [t for t in after_cut if "Your coding chain this turn" in t and RULING in t]
    sha = outcome.authored[0].commit_sha[:10]
    assert f"- you, to the human: {QUESTION}" in restated
    assert f"- the human, to you: {RULING}" in restated and NUDGE in restated
    assert f"- brief spec1 (tool_0): committed {sha}; version" in restated
    assert "locked (its link committed), receipt analyst_lead:r" in restated
    # The ledger rebuild replays the rewrite with the same restated text.
    (turn,) = history.turns_for(monitor.jsonl_path, "analyst_lead").values()
    assert any(restated == t for t in _texts(turn.messages))


def test_the_state_reaches_the_next_cycle_and_a_seat_in_a_new_process(tmp_path, monkeypatch):
    """After the cycle, the lead's pin names its briefs as they ended; a lead seat built anew on
    the same ledger (a resumed process) starts from the same exchange."""
    outcome, model, built, queries, reviews, repo, store, monitor = _lead_cycle(
        tmp_path, monkeypatch, [[CHAIN], ASK, WAIT, [SUBMIT], [SUBMIT], *FINISH],
    )
    pin = model.lead._pin_state()
    assert "Your briefs of earlier cycles, as they ended:" in pin
    assert f"brief spec2 (tool_1): committed {outcome.authored[1].commit_sha[:10]}" in pin
    fresh = AnalystLeadAgent(model=model, prompt="lead", monitor=monitor)
    fresh.agent_key = "analyst_lead"
    assert fresh.human_exchange == [("to", QUESTION), ("from", RULING)]
    assert f"- the human, to you: {RULING}" in fresh._pin_state()


SECTIONS = {"analysis": "a", "done": "The chain committed.", "open_items": "None",
            "current_work": "Writing the report.", "next_steps": "File.", "trajectory": "None",
            "needed": [], "paper_digests": []}


def test_a_compaction_after_the_chain_restates_it_in_the_record(tmp_path, monkeypatch):
    """The lead's turn nears its window after the chain finished: the compaction record carries the
    exchange with the human word for word and the chain as the runtime holds it (C3, C4)."""
    from auto_research.harness import context
    from auto_research.models import ModelResponse
    from auto_research.models.types import RoleModelConfig

    _config(monkeypatch, cache_ttl_s={"default": 3600.0})
    one = ("author_chain", {"first_link": _link(0), "additional_links": [], "rationale": "r"})
    look = [("list_dir", {"path": str(tmp_path)})]

    def near_the_window(lead, model):
        model.config = RoleModelConfig(name="m", provider="deepseek", model="deepseek-flash",
                                       context_tokens=100_000)
        real = model.call

        async def call(messages, **kwargs):  # the lead's own fork answers its structured call
            if kwargs.get("schema") is not None:
                return ModelResponse(parsed=dict(SECTIONS))
            model.prompt_tokens = 95_000 if any(
                isinstance(m, ModelMessage) and m.role == "user" and "list_dir" in str(m.content)
                for m in messages) or len(messages) > 12 else None
            return await real(messages, **kwargs)
        model.call = call

    outcome, model, built, queries, reviews, repo, store, monitor = _lead_cycle(
        tmp_path, monkeypatch, [[one], ASK, WAIT, [SUBMIT], look, look, look, *FINISH],
        setup=near_the_window,
    )
    records = [t for sent in model.sent for m in sent if context.is_compaction_message(m)
               for t in [m.content]]
    assert records, "a compaction ran"
    assert RULING in records[-1] and NUDGE in records[-1]
    assert f"- brief spec1 (tool_0): committed {outcome.authored[0].commit_sha[:10]}" in records[-1]


def test_a_workers_exchange_survives_its_compaction(tmp_path, monkeypatch):
    """Every unit keeps its exchange (ruling A): a worker told by the human mid-turn reads the
    human's words, word for word and as direction, in its compaction record."""
    from auto_research.harness import context

    _config(monkeypatch)
    seat = _Seat(tmp_path, [_fit(0, 85_000), _fork(), END])
    seat.worker.run_control.add_steer(KEY, "Use the 2-8 keV band for every fit.", sender="human",
                                      kind="steer")
    seat.turn()
    assert seat.worker.human_exchange == [("from", "Use the 2-8 keV band for every fit.")]
    records = [m.content for sent, _ in seat.provider.turns() for m in sent
               if context.is_compaction_message(m)]
    assert records and 'human → you: "Use the 2-8 keV band for every fit."' in records[-1]
    assert NUDGE in records[-1]


def test_a_compacted_seed_restates_the_earlier_turns_exchange(tmp_path, monkeypatch):
    """At a turn boundary the earlier turn is compacted (``_history_seed``): the new turn's opening
    carries the exchange with the human word for word."""
    from auto_research.harness import context
    from auto_research.schemas import AnalysisTask
    from tests.test_session_history import _setup

    worker, model, store, monitor = _setup(tmp_path)
    worker.run_control = control = RunControl()
    control.add_steer(worker.agent_key, "Report the 90% upper limits only.", sender="human",
                      kind="steer")
    asyncio.run(worker.analyze(AnalysisTask(question="one")))
    asyncio.run(worker.analyze(AnalysisTask(question="two")))
    (turn2,) = list(history.turns_for(monitor.jsonl_path, worker.agent_key).values())[-1:]
    opening = next(m.content for m in turn2.messages if context.is_compaction_message(m))
    assert 'human → you: "Report the 90% upper limits only."' in opening and NUDGE in opening


def test_the_next_cycle_opens_with_the_exchange_and_the_earlier_chain(tmp_path, monkeypatch):
    """Review of C4 (B5b): the lead's next cycle opens on its earlier turn's compaction record, which
    restates word for word the human's ruling and the briefs as they ended."""
    from auto_research.schemas import AnalysisTask, AnalystReport
    from auto_research.schemas.toolspec import AnalystToolRequest
    from tests.test_chain_advance import _coder_member, _wire

    control = RunControl()
    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl")
    lead, model, built, queries, reviews, repo, store = _wire(
        tmp_path, monkeypatch, [[CHAIN], ASK, WAIT, [SUBMIT], [SUBMIT], *FINISH, *FINISH],
        verdicts=[True, True], monitor=monitor, run_control=control, seat=True, human=_human,
    )
    worker = AnalystReport(summary="w0")
    # The worker's tool_request brief, handed to the lead on the debate's edge (CLAUDE.md §9.8).
    requests = {"analyst_worker_0": AnalystToolRequest(
        arguments=[{"name": "x", "kind": "parameter"}], returns=[{"key": "y"}],
        science_context="c", expected_behavior="b", proposed_tool_name="t",
        validation_data=[{"store": "db", "bucket": "data", "key": "k/s/a.dat", "version_id": "v1"}],
    )}
    for _ in range(2):
        asyncio.run(lead.run_cycle(
            AnalysisTask(question="q"), [worker], sources=["analyst_worker_0"], rounds_left=1,
            tool_requests=requests,
            author_budget=3, toolkit_root=repo, worktree_base=tmp_path / "wt", direct_branch="ai",
            coder=_coder_member("fake-model"),
        ))
    from auto_research.harness import context

    first_of_cycle_two = model.sent[-2]           # write_report, then turn_end
    opening = _texts(first_of_cycle_two)[1]
    assert opening.startswith(context.COMPACTION_HEAD)
    assert f'human → you: "{RULING}"' in opening
    assert "Your briefs of earlier cycles, as they ended:" in opening
    assert opening.rstrip().split("\n")[-1].startswith(context.RESUME_LINE)


def test_a_restated_block_is_taken_out_and_the_text_around_it_kept():
    """Review of C4: what follows a restated block in a longer text stays; the block goes."""
    from auto_research.agents import compaction

    text = f"before\n{compaction.restated('the human, to you: ' + RULING)}\nafter"
    read = compaction.without_restated(text)
    assert "before" in read and "after" in read and RULING not in read


def test_a_text_put_back_unshown_is_kept_once_when_it_is_shown(tmp_path):
    """Review of C4: a human text drained in the batch that files turn_end goes back to the inbox
    unshown (D5); the exchange keeps it when the next turn shows it, once."""
    from auto_research.agents.react import ToolOutcome
    from auto_research.models import ModelResponse, ToolCall

    control = RunControl()

    from auto_research.agents.react import ReadOnlyToolProvider

    async def note(args):
        control.add_steer(KEY, "Keep the 2-8 keV band.", sender="human", kind="steer")
        return ToolOutcome(text="ok")

    def Tools():  # a production provider carrying `note`; its turn_end is the report surface's
        return ReadOnlyToolProvider(
            roots=[tmp_path], include_text_search=False, include_open_paper=False,
            turn_end_validator=lambda: [],
            extra_tools=[({"name": "note", "description": "note",
                           "input_schema": {"type": "object", "properties": {}}}, note)])

    class Model:
        def __init__(self):
            self.script = [[("note", {}), ("turn_end", {})], [("turn_end", {})]]

        async def call(self, messages, **kwargs):
            batch = self.script.pop(0)
            return ModelResponse(tool_calls=[ToolCall(id=f"{n}{len(self.script)}", name=n,
                                                      arguments=a) for n, a in batch])

    worker = AnalystWorkerAgent(model=Model(), prompt="w")
    worker.agent_key, worker.run_control = KEY, control
    for _ in range(2):
        asyncio.run(worker._react_loop(
            seed_messages=[ModelMessage(role="user", content="TASK")], tools=Tools(),
            action="analyze", cap=5, terminal_tools=frozenset({"turn_end"}),
        ))
    assert worker.human_exchange == [("from", "Keep the 2-8 keV band.")]


def test_a_new_process_restores_the_steers_and_the_earlier_chain(tmp_path, monkeypatch):
    """Review of C4: a seat built anew on the run's ledger starts with the human's /steer texts
    too, and the lead with its earlier cycles' chain lines (recorded when each cycle ended)."""
    outcome, model, built, queries, reviews, repo, store, monitor = _lead_cycle(
        tmp_path, monkeypatch, [[CHAIN], ASK, WAIT, [SUBMIT], [SUBMIT], *FINISH],
        setup=lambda lead, m: lead.run_control.add_steer(
            "analyst_lead", "Keep every link's figures as PNG.", sender="human", kind="steer"),
    )
    original = model.lead.human_exchange
    assert ("from", "Keep every link's figures as PNG.") in original
    fresh = AnalystLeadAgent(model=model, prompt="lead", monitor=monitor)
    fresh.agent_key = "analyst_lead"
    assert fresh.human_exchange == original, "the ledger holds the same exchange, steers included"
    pin = fresh._pin_state()
    assert "Your briefs of earlier cycles, as they ended:" in pin
    assert f"brief spec1 (tool_0): committed {outcome.authored[0].commit_sha[:10]}" in pin


def test_a_close_that_raises_still_releases_the_chain_driver(tmp_path, monkeypatch):
    """Review of C4: the pin never restates a dead driver's chain."""
    import pytest

    from auto_research.agents.roles import _ChainDriver

    real = _ChainDriver.close

    async def close(self):
        await real(self)
        raise RuntimeError("the close failed")

    monkeypatch.setattr(_ChainDriver, "close", close)
    holder = {}
    with pytest.raises(RuntimeError, match="the close failed"):
        _lead_cycle(tmp_path, monkeypatch, [[CHAIN], [SUBMIT], [SUBMIT], *FINISH],
                    setup=lambda lead, m: holder.setdefault("lead", lead))
    lead = holder["lead"]
    assert lead._chain_driver is None and "Your coding chain this turn" not in (lead._pin_state() or "")
    assert lead.tools.cycle is None and lead.tools.report_workspace is None, "the provider is restored"


def test_a_link_the_run_ended_reads_as_ended_with_the_run(monkeypatch):
    """Review of C4b: a link still open when a stop ends the run is told as such in the chain
    lines recorded for later cycles, never as merely filed."""
    from tests.test_lead_forms import _driver_with

    driver, messages, aio = _driver_with(monkeypatch, ["committed"])
    aio.run(driver.advance())                      # link 1 opens
    control = RunControl()
    control.request_stop("human /stop")
    driver.lead.run_control = control
    aio.run(driver.close())                        # the run-ending close leaves it to the stop
    (line,) = driver.state_lines()
    assert "its coding session ended with the run; the stop's cleanup resets its work" in line


def test_a_cleanup_failure_never_replaces_the_cycles_own_failure(tmp_path, monkeypatch):
    """Review of C4b: the lead's model call fails, then the driver's close raises too: the
    model failure leaves run_cycle (the debate charges its credits), and the provider is restored."""
    import pytest

    from auto_research.agents.roles import ModelCallFailed, _ChainDriver
    from tests.test_chain_advance import _wire

    real = _ChainDriver.close

    async def close(self):
        await real(self)
        raise RuntimeError("the close failed")

    def fails(model):
        raise RuntimeError("upstream overloaded")

    monkeypatch.setattr(_ChainDriver, "close", close)
    lead, model, built, queries, reviews, repo, store = _wire(
        tmp_path, monkeypatch, [[CHAIN], fails], verdicts=[], monitor=RunMonitor(
            run_id="r1", jsonl_path=tmp_path / "monitor.jsonl"))
    from auto_research.schemas import AnalysisTask, AnalystReport
    from auto_research.schemas.toolspec import AnalystToolRequest
    from tests.test_chain_advance import _coder_member

    worker = AnalystReport(summary="w0")
    # The worker's tool_request brief, handed to the lead on the debate's edge (CLAUDE.md §9.8).
    requests = {"analyst_worker_0": AnalystToolRequest(
        arguments=[{"name": "x", "kind": "parameter"}], returns=[{"key": "y"}],
        science_context="c", expected_behavior="b", proposed_tool_name="t",
        validation_data=[{"store": "db", "bucket": "data", "key": "k/s/a.dat", "version_id": "v1"}],
    )}
    with pytest.raises(ModelCallFailed) as raised:
        asyncio.run(lead.run_cycle(
            AnalysisTask(question="q"), [worker], sources=["analyst_worker_0"], rounds_left=1,
            tool_requests=requests,
            author_budget=3, toolkit_root=repo, worktree_base=tmp_path / "wt", direct_branch="ai",
            coder=_coder_member("fake-model"),
        ))
    assert raised.value.cycle_outcome is not None
    assert lead.tools.cycle is None and lead.tools.report_workspace is None, "the provider is restored"
    assert lead._chain_driver is None


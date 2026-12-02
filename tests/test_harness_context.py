"""Context management in the harness (``auto_research.harness.context``, Phase 3 step 1, B5, B5b).

Driven two ways, with only the provider network faked (a scripted provider beneath a real
``ModelHandle``):

- directly, as a bare-harness unit would use it: ``run_loop`` with the context hooks over a
  ``ContextHost`` made of plain callables (no role, no receipts), and the context functions alone;
- through a real role turn (``AnalystAgent`` on a production read-only provider), where the
  host is the role's (``agents.compaction.context_host``): the fork is the role's own model, the
  human's words are restated by code, and the ledger replays the compaction.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from auto_research.agents import compaction, history
from auto_research.agents.react import ToolOutcome
from auto_research.agents.roles import AnalystAgent
from auto_research.env import CompactionConfig
from auto_research.harness import context
from auto_research.harness.loop import run_loop
from auto_research.harness.tools import Tool, ToolSet
from auto_research.models.types import (
    ModelHandle,
    ModelMessage,
    ModelResponse,
    ModelUsage,
    RoleModelConfig,
    ToolCall,
    ToolResultMessage,
    ToolResultPart,
)
from auto_research.monitor import RunMonitor
from auto_research.run_control import RunControl
from auto_research.schemas import FigureRef

KEY = "analyst_worker_0"
RESTATED_SECRET = "the exact words code restates"


def _on(monkeypatch, *, enabled: bool = True):
    monkeypatch.setattr("auto_research.env.compaction_config",
                        lambda: CompactionConfig(enabled=enabled, cache_ttl_s={"default": 3600.0}))


class _Provider:
    """The network: answers each call from a script and keeps what it was sent."""

    def __init__(self, script):
        self.script = list(script)
        self.sent: list[list] = []

    async def call(self, messages, config, **kwargs):
        self.sent.append(list(messages))
        if not self.script:
            raise AssertionError("a model call past the end of the script")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _member(provider: str = "deepseek") -> RoleModelConfig:
    """A member with a 100k-token input limit (the forced line ~67k: 100k less 20k less 13k)."""
    model = {"deepseek": "deepseek-flash", "anthropic": "claude-sonnet-5"}.get(provider, "m")
    return RoleModelConfig(name="m", provider=provider, model=model, context_tokens=100_000)


def _fits(n: int, *, end: str = "finish", **extra) -> list[ModelResponse]:
    """``n`` calls to ``fit``, each reporting a 95k-token prompt, then the terminal call."""
    script = [ModelResponse(stop="tool_use",
                            tool_calls=[ToolCall(id=f"f{i}", name="fit", arguments={"i": i})],
                            usage=ModelUsage(input_tokens=95_000), **extra)
              for i in range(n)]
    script.append(ModelResponse(stop="tool_use", tool_calls=[ToolCall(id="end", name=end)]))
    return script


SECTIONS = {"analysis": "a", "done": "Fitted the model.", "open_items": "None",
            "current_work": "Fitting.", "next_steps": "File.", "trajectory": "Simplest first.",
            "needed": [], "paper_digests": []}


class _Fork:
    """The fork's network: what it read, and a scripted answer (or an exception)."""

    def __init__(self, answer=None):
        self.answer = dict(SECTIONS) if answer is None else answer
        self.read: list[tuple[list, list, str | None]] = []

    async def __call__(self, messages, definitions, feedback, guide=""):
        self.read.append((list(messages), list(definitions), feedback))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return ModelResponse(parsed=self.answer)


class _Unit:
    """A bare-harness unit's side of context: ledger lines, a member, a fork, what it restates."""

    def __init__(self, *, member=None, fork=None, told=None, chain=None, window=100_000):
        self.events: list[tuple[str, int, dict]] = []
        self.fork = fork or _Fork()
        self.host = context.ContextHost(
            label="unit",
            record=self.record,
            member=lambda: member if member is not None else _member(),
            window=lambda m: window,
            encode=history.encode_message,
            part=lambda kind, *, turn, **extra: {"history": {
                "part": kind, "turn": turn,
                **{k: (len(v) if k in ("figures", "documents") else v) for k, v in extra.items()},
            }},
            fork=self.fork,
            exchange=lambda: [("from", told)] if told else [],
            chain=lambda: chain,
        )

    async def record(self, event, *, level, summary, data=None):
        self.events.append((event, level, dict(data or {})))

    def named(self, event):
        return [d for e, _, d in self.events if e == event]


class _LoopHost:
    label = "unit"
    agent = "unit_0"

    async def record(self, kind, *, level, summary, data=None):
        return None

    def part(self, kind, **extra):
        return {}

    async def model_turn(self, response, iteration, *, in_history, definitions):
        return None


def _fit_tool(on_call=None) -> Tool:
    async def run(args):
        if on_call is not None:
            on_call(args)
        # A tool output carrying a restated block: the summariser reads it without that block.
        return ToolOutcome(text=f"fit {args.get('i')} " + context.restated(RESTATED_SECRET)
                           + " " + "z" * 2000)
    return Tool(name="fit", description="fit",
                input_schema={"type": "object", "properties": {"i": {}}}, execute=run)


def _finish() -> Tool:
    async def run(args):
        return ToolOutcome(text="done")
    return Tool(name="finish", description="finish",
                input_schema={"type": "object", "properties": {}}, execute=run, terminal=True)


def _figure(path, i: int) -> FigureRef:
    return FigureRef(path=path, caption=f"f{i}", mime_type="image/png", produced_by="fit",
                     created_at=datetime.now(UTC), sha256=f"{i:064x}")


def _run(unit, script, *, hooks, tools=None, cap=20, member=None):
    provider = _Provider(script)
    model = ModelHandle(role="t", provider=provider, config=member or _member())
    messages = [ModelMessage(role="system", content="SYSTEM"),
                ModelMessage(role="user", content="TASK")]
    session = context.open_session(messages)
    result = asyncio.run(run_loop(
        model=model, messages=messages, tools=ToolSet(tools or [_fit_tool(), _finish()]),
        host=_LoopHost(), action="act", turn_id="t1", cap=cap, hooks=hooks, session=session,
    ))
    return result, provider, session


# ── directly: a bare-harness unit ────────────────────────────────────────────────────────


def test_a_bare_unit_compacts_at_the_forced_line_after_the_cut_it_was_handed(monkeypatch):
    _on(monkeypatch)
    unit = _Unit(told="THE HUMAN SAID", chain="THE RUNTIME HOLDS")
    pending: list = []
    order: list[str] = []

    async def cut(messages):
        order.append("cut")

    def first_fit(args):
        if args.get("i") == 0:
            pending.append(cut)  # a cut handed over in a tool round, taken at the next boundary

    hooks = [context.ContextBookkeeping(unit.host),
             context.ContextCompaction(unit.host, cut=lambda: pending.pop() if pending else None)]
    result, provider, session = _run(unit, _fits(3), hooks=hooks,
                                     tools=[_fit_tool(first_fit), _finish()])

    assert result.terminal_call == ("finish", {})
    assert order == ["cut"] and len(unit.fork.read) >= 1
    # The fork read the live conversation unchanged, with the tools the last call declared.
    messages, definitions, feedback = unit.fork.read[0]
    assert [m.content for m in messages[:2]] == ["SYSTEM", "TASK"] and feedback is None
    assert [d["name"] for d in definitions] == ["fit", "finish"]
    after = next(sent for sent in provider.sent if any(context.is_compaction_message(m) for m in sent))
    assert [m.content for m in after[:2]] == ["SYSTEM", "TASK"], "system and task kept whole"
    text = after[2].content
    assert "THE HUMAN SAID" in text and "THE RUNTIME HOLDS" in text and "Fitted the model." in text
    assert not any(isinstance(m, ModelResponse) for m in after[:3]) and len(after) == 3
    (compacted, *_) = unit.named("unit.act.compaction")
    assert compacted["trigger"] == "forced" and compacted["window"] == 100_000
    assert compacted["history"]["op"] == "compact" and compacted["history"]["version"] == 2
    assert session["task_index"] == 1


def test_a_busy_unit_compacts_only_at_the_forced_line_and_a_disabled_config_never(monkeypatch):
    """User ruling 2026-11-20: an open coding link (``busy``) holds a cold-cache compaction only; a
    forced one runs, and the unit is told where the record sits (``rebase``)."""
    _on(monkeypatch)
    busy = _Unit()
    anchors: list[int] = []
    _run(busy, _fits(4), hooks=[context.ContextBookkeeping(busy.host),
                                context.ContextCompaction(busy.host, busy=lambda: True,
                                                          rebase=lambda m, i: anchors.append(i))])
    assert busy.fork.read and busy.named("unit.act.compaction")[0]["trigger"] == "forced"
    assert anchors and set(anchors) == {2}, "system, task, then the record"

    monkeypatch.setattr("auto_research.env.compaction_config", lambda: CompactionConfig(
        enabled=True, cache_ttl_s={"default": 0.0}, cold_min_tokens=0))
    cold = _Unit()
    script = [ModelResponse(stop="tool_use", tool_calls=[ToolCall(id=f"f{i}", name="fit", arguments={"i": i})],
                            usage=ModelUsage(input_tokens=1_000)) for i in range(3)]
    script.append(ModelResponse(stop="tool_use", tool_calls=[ToolCall(id="end", name="finish")]))
    _run(cold, script, hooks=[context.ContextBookkeeping(cold.host),
                              context.ContextCompaction(cold.host, busy=lambda: True)])
    assert cold.fork.read == [] and cold.named("unit.act.compaction") == [], "a cold cache waits"

    _on(monkeypatch, enabled=False)
    off = _Unit()
    _run(off, _fits(4), hooks=[context.ContextBookkeeping(off.host),
                               context.ContextCompaction(off.host)])
    assert off.fork.read == [] and off.named("unit.act.compaction") == []


def test_a_cut_resets_the_size_the_trigger_reads(monkeypatch):
    """A cut shrinks the conversation before the trigger runs: the last prompt's size no longer
    describes it, so no forced compaction follows the cut on the stale size (review 2026-11-20)."""
    _on(monkeypatch)
    unit = _Unit()
    pending: list = []
    sizes: list[int] = []

    async def cut(messages):  # what a coding-span cut does: system, task, the first round
        messages[:] = messages[:4]
        sizes.append(len(messages))

    script = [ModelResponse(stop="tool_use", tool_calls=[ToolCall(id="f0", name="fit", arguments={"i": 0})],
                            usage=ModelUsage(input_tokens=2_000)),
              ModelResponse(stop="tool_use", tool_calls=[ToolCall(id="f1", name="fit", arguments={"i": 1})],
                            usage=ModelUsage(input_tokens=95_000)),
              ModelResponse(stop="tool_use", tool_calls=[ToolCall(id="end", name="finish")])]

    def on(args):
        if args.get("i") == 1:  # the call that closes the link hands over its cut
            pending.append(cut)

    _run(unit, script, hooks=[context.ContextBookkeeping(unit.host),
                              context.ContextCompaction(unit.host, cut=lambda: pending.pop() if pending else None,
                                                        busy=lambda: True)],
         tools=[_fit_tool(on), _finish()])
    assert sizes == [4]
    assert unit.named("unit.act.compaction") == [], "the trigger read the conversation the cut left"


def test_the_trigger_reads_the_adapters_size_never_the_billed_usage(monkeypatch):
    """C2 (user ruling 2026-12-02): a tool search's billed usage sums its passes; the size the
    forced trigger reads is the one the adapter set (Anthropic's ``message_start``)."""
    _on(monkeypatch)

    def script(size: int) -> list[ModelResponse]:
        return [*(ModelResponse(stop="tool_use", tool_calls=[ToolCall(id=f"f{i}", name="fit", arguments={"i": i})],
                                usage=ModelUsage(input_tokens=4, cache_read_tokens=90_000),
                                prompt_tokens=size) for i in range(2)),
                ModelResponse(stop="tool_use", tool_calls=[ToolCall(id="end", name="finish")])]

    small = _Unit()
    _run(small, script(2_000), hooks=[context.ContextBookkeeping(small.host), context.ContextCompaction(small.host)])
    assert small.named("unit.act.compaction") == [], "the summed usage (90,004) is past the line"
    large = _Unit()
    _run(large, script(95_000), hooks=[context.ContextBookkeeping(large.host), context.ContextCompaction(large.host)])
    assert large.named("unit.act.compaction")[0]["trigger"] == "forced"


def test_a_fork_that_raises_leaves_a_code_only_compaction(monkeypatch):
    _on(monkeypatch)
    unit = _Unit(fork=_Fork(RuntimeError("fork down")))
    result, provider, session = _run(unit, _fits(3), hooks=[context.ContextBookkeeping(unit.host),
                                                            context.ContextCompaction(unit.host)])
    assert result.terminal_call == ("finish", {})
    (event, *_) = unit.named("unit.act.compaction")
    assert event["mode"] == "code" and "fork down" in event["problems"][0]
    assert len(unit.fork.read) == len(unit.named("unit.act.compaction")), "no retry on a raise"


def test_a_fault_in_our_own_compaction_input_is_a_harness_fault(monkeypatch):
    """§9.3.8: only the fork call is contained; building the record is our own code, and a fault
    there ends the turn as the unit's recorded failure."""
    from dataclasses import replace

    from auto_research.harness.loop import HarnessFault

    _on(monkeypatch)
    unit = _Unit()

    def broken():
        raise ValueError("a fault in the unit's own facts")

    host = replace(unit.host, chain=broken)
    with pytest.raises(HarnessFault) as caught:
        _run(unit, _fits(3), hooks=[context.ContextBookkeeping(host), context.ContextCompaction(host)])
    assert isinstance(caught.value.cause, ValueError)


def test_a_bare_unit_runs_the_context_hooks_without_opening_a_session(monkeypatch):
    """A bare-harness unit that passes no session: the hooks open one on first use."""
    _on(monkeypatch)
    unit = _Unit()
    model = ModelHandle(role="t", provider=_Provider(_fits(3)), config=_member())
    messages = [ModelMessage(role="system", content="S"), ModelMessage(role="user", content="T")]
    result = asyncio.run(run_loop(
        model=model, messages=messages, tools=ToolSet([_fit_tool(), _finish()]), host=_LoopHost(),
        action="a", turn_id="t", cap=20,
        hooks=[context.ContextBookkeeping(unit.host), context.ContextCompaction(unit.host)],
    ))
    assert result.terminal_call == ("finish", {})
    assert unit.fork.read, "the compaction ran on the opened session"
    assert [m.content for m in result.messages[:2]] == ["S", "T"], "the task was found and kept"


def test_a_resumed_session_keeps_its_place_and_counts(monkeypatch):
    messages = [ModelMessage(role="system", content="S"), ModelMessage(role="user", content="T"),
                ModelMessage(role="user", content="a later text")]
    session = context.open_session(messages)
    assert session == {"task_index": 2, "prompt_tokens": 0, "since": 0, "sent_len": 3}
    session.update(task_index=1, since=1, prompt_tokens=7)
    messages.append(ModelMessage(role="user", content="more"))
    assert context.open_session(messages, session) == {"task_index": 1, "prompt_tokens": 7,
                                                       "since": 1, "sent_len": 4}


def test_a_compaction_replays_under_either_recorded_shape():
    tail = [ModelMessage(role="system", content="S"), ModelMessage(role="user", content="T"),
            ModelResponse(tool_calls=[ToolCall(id="a", name="fit")])]
    old = {"op": "compact", "head": [0], "kept": [], "task": 1, "tail_start": 3, "summary": "x"}
    assert compaction.apply_compaction(tail, old)[2].content.startswith(
        compaction.RECEIPT_SUMMARY_NOTE)
    assert compaction.apply_compaction(tail, {**old, "note": "[H]"})[2].content == "[H]\nx"
    new = {"op": "compact", "version": 2, "head": [0], "task": 1, "message": "RECORD", "figures": []}
    assert [m.content for m in context.apply_compaction(tail, new)] == ["S", "T", "RECORD"]


def test_a_server_compaction_is_recorded_as_an_anomaly_and_refused_thinking_dropped(monkeypatch):
    _on(monkeypatch)
    unit = _Unit()
    thought = ModelResponse(
        stop="tool_use", tool_calls=[ToolCall(id="f0", name="fit", arguments={"i": 0})],
        provider_parts=[{"type": "thinking", "thinking": "t"},
                        {"type": "tool_use", "id": "f0", "name": "fit", "input": {"i": 0}}],
    )
    refused = ModelResponse(
        stop="tool_use", tool_calls=[ToolCall(id="f1", name="fit", arguments={"i": 1})],
        provider_parts=[{"type": "tool_use", "id": "f1", "name": "fit", "input": {"i": 1}}],
        context_edits=[{"type": "thinking_dropped", "from_message": 1},
                       {"type": "compaction", "summary_chars": 3}],
    )
    result, provider, session = _run(
        unit, [thought, refused, ModelResponse(stop="tool_use",
                                               tool_calls=[ToolCall(id="end", name="finish")])],
        hooks=[context.ContextBookkeeping(unit.host)])
    assert unit.named("unit.act.server_compaction"), "a server compaction is switched off"
    assert unit.named("unit.act.thinking_dropped")[0]["edit"]["from_message"] == 1
    assert unit.named("unit.act.thinking_stripped")[0]["history"]["op"] == "strip_thinking"
    earlier = next(m for m in result.messages if isinstance(m, ModelResponse))
    assert [p["type"] for p in earlier.provider_parts] == ["tool_use"]


def test_the_turn_boundary_seed_is_a_compaction_of_the_earlier_turn(monkeypatch, tmp_path):
    _on(monkeypatch)
    assert asyncio.run(context.history_seed(_Unit().host, prompt="P", earlier=None)) == ([], None)
    figures = [_figure(tmp_path / f"f{i}.png", i) for i in range(3)]
    earlier_messages = [
        ModelMessage(role="system", content="P"),
        ModelMessage(role="user", content="EARLIER TASK"),
        ModelResponse(tool_calls=[ToolCall(id="a", name="fit", arguments={"i": 0})]),
        ToolResultMessage(results=[ToolResultPart(tool_call_id="a", name="fit", content="out",
                                                  figures=figures)]),
        ModelResponse(tool_calls=[ToolCall(id="b", name="fit")]),  # unanswered: left out
    ]
    unit = _Unit(chain="STATE")
    earlier = context.Earlier(through="t0", messages=earlier_messages, definitions=[])
    opening, base = asyncio.run(context.history_seed(unit.host, prompt="P", earlier=earlier))
    assert base == {"through": "t0", "view": "compacted", "count": 0, "compaction": 1}
    assert [m.role for m in opening] == ["system", "user"] and opening[0].content == "P"
    text = opening[1].content
    assert "EARLIER TASK" in text and "STATE" in text and "] fit → no receipt" in text
    assert opening[1].figures == context.keep_newest([figures])
    assert unit.fork.read == [], "a small earlier turn is compacted by code alone"
    assert unit.named("unit.history.compaction")[0]["through"] == "t0"


def test_media_pressure_compacts_only_when_the_compaction_would_relieve_it(tmp_path):
    from PIL import Image

    png = tmp_path / "f.png"
    Image.new("RGB", (64, 64), (1, 2, 3)).save(png, format="PNG")
    figure = _figure(png, 0)
    plots = [ToolResultMessage(results=[ToolResultPart(tool_call_id=f"c{i}", name="plot",
                                                       content="ok", figures=[figure])])
             for i in range(500)]
    task = [ModelMessage(role="user", content="task")]
    vision = RoleModelConfig(name="f", provider="deepseek", model="deepseek-flash")
    assert context.media_trigger(vision, plots, task) == "media"  # 500 of 600 images, past 80%
    assert context.media_trigger(vision, plots, plots) is None, "kept media: no compaction"
    assert context.image_tokens(png) == 9  # ⌈64/28⌉²
    # Only the header is read: a file cut short after it is still costed by its size.
    big = tmp_path / "big.png"
    Image.new("L", (3000, 1000)).save(big, format="PNG")
    cut = tmp_path / "cut.png"
    cut.write_bytes(big.read_bytes()[:200])
    assert context.image_tokens(cut) == context.image_tokens(big) == 92 * 31
    assert context.image_tokens(tmp_path / "missing.png") == context.UNREADABLE_IMAGE_TOKENS


# ── through a real role turn: the role is the host ───────────────────────────────────────


def _fit_provider(tmp_path):
    """A production read-only provider carrying ``fit`` (its turn_end composed by the loop's
    report surface, B1)."""
    from auto_research.agents.react import ReadOnlyToolProvider

    async def fit(args):
        return ToolOutcome(text=f"fit result {args.get('i')} " + "z" * 2000)

    definition = {"name": "fit", "description": "fit",
                  "input_schema": {"type": "object", "properties": {"i": {}}}}
    return ReadOnlyToolProvider(roots=[tmp_path], include_text_search=False,
                                include_open_paper=False, turn_end_validator=lambda: [],
                                extra_tools=[(definition, fit)])


def test_a_role_turn_bounds_its_context_through_the_harness_with_its_own_host(tmp_path, monkeypatch):
    """The role is the host: its own model answers the fork (tools refused, structured output),
    code restates the human's ruling word for word, and the ledger replays the compaction."""
    _on(monkeypatch)
    script = _fits(3, end="turn_end")
    # The role's own model answers its fork: the structured call, between its turns.
    fork_answer = ModelResponse(parsed=dict(SECTIONS))

    class _SeatNetwork(_Provider):
        async def call(self, messages, config, **kwargs):
            if kwargs.get("schema") is not None:
                self.forks.append((list(messages), kwargs))
                return fork_answer
            return await super().call(messages, config, **kwargs)

    provider = _SeatNetwork(script)
    provider.forks = []
    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=3)
    worker = AnalystAgent(model=ModelHandle(role="analyst", provider=provider,
                                                  config=_member()),
                                prompt="w", monitor=monitor)
    worker.agent_key = KEY
    ruling = "keep the band at 2-8 keV"
    worker.run_control = control = RunControl()
    control.add_steer(KEY, ruling, sender="human", kind="steer")  # the production inbox path
    seed = [ModelMessage(role="system", content="w"), ModelMessage(role="user", content="TASK")]
    asyncio.run(worker._react_loop(
        seed_messages=seed, tools=_fit_provider(tmp_path), action="analyze", cap=20,
        terminal_tools=frozenset({"turn_end"}), task_receipt="input:h1",
    ))

    # The fork is the role's own model: tools declared and refused, the sections' schema.
    fork_messages, kwargs = provider.forks[0]
    assert kwargs["tool_choice"] == "none" and kwargs["schema"] is compaction.CompactionSections
    assert fork_messages[-1].content.startswith("RESPOND WITH THE STRUCTURED RECORD ONLY")
    after = next(sent for sent in provider.sent if any(context.is_compaction_message(m) for m in sent))
    (text,) = [m.content for m in after if context.is_compaction_message(m)]
    # C4: the human's words, restated by code word for word and as direction.
    assert f'human → you: "{ruling}"' in text and "Fitted the model." in text
    rewrite = next(json.loads(line)["data"]["history"] for line in
                   monitor.jsonl_path.read_text().splitlines()
                   if json.loads(line)["event"] == f"{AnalystAgent.role}.analyze.compaction")
    assert rewrite["version"] == 2 and rewrite["message"] == text
    # The ledger rebuild replays the compaction: every call's input is what was sent.
    (turn,) = history.turns_for(monitor.jsonl_path, KEY).values()
    assert [[history.encode_message(m) for m in c.messages] for c in turn.calls] == [
        [history.encode_message(m) for m in sent] for sent in provider.sent
    ]

    # The next turn's seed goes through the harness too: the earlier turn compacted.
    opening, base = asyncio.run(worker._history_seed())
    assert base["through"] == turn.id and base["view"] == "compacted" and base["count"] == 0
    assert opening[0].content == "w" and context.is_compaction_message(opening[1])


@pytest.mark.parametrize("name", ["keep_newest", "image_tokens", "IMAGE_BUDGET_TOKENS",
                                  "has_server_compaction", "KEEP_RECENT_TURNS"])
def test_the_old_import_paths_name_the_harness_objects(name):
    from auto_research.agents import images, roles

    source = images if hasattr(images, name) else compaction
    assert getattr(source, name) is getattr(context, name)
    assert roles._media_trigger is context.media_trigger
    assert history.strip_thinking is context.strip_thinking

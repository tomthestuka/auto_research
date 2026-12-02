"""Compaction at the provider boundary and under media pressure (B5b: one mechanism, ours; provider
server compaction off). No LLM, no network: the model is a scripted fake standing in for the
provider; the loop, the compaction, the ledger rebuild and the request builders are production's.
The class layout, the fork, carry-forward and the triggers are in ``tests/test_compaction_classes.py``.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from auto_research.agents import compaction, history
from auto_research.agents.react import ToolOutcome
from auto_research.agents.roles import AnalystAgent
from auto_research.env import CompactionConfig
from auto_research.models.types import (
    ModelMessage,
    ModelResponse,
    ModelUsage,
    RoleModelConfig,
    ToolCall,
    ToolResultMessage,
    ToolResultPart,
)
from auto_research.monitor import RunMonitor
from tests.vendor_wire import over_the_wire

KEY = "analyst_worker_0"
SECTIONS = {"analysis": "a", "done": "Plotted.", "open_items": "None", "current_work": "Plotting.",
            "next_steps": "File.", "trajectory": "None",
            "needed": [], "paper_digests": []}


def _on(monkeypatch):
    monkeypatch.setattr("auto_research.env.compaction_config",
                        lambda: CompactionConfig(enabled=True, cache_ttl_s={"default": 3600.0}))


def test_compaction_config_reads_its_keys(monkeypatch):
    from auto_research.env import compaction_config

    monkeypatch.setattr("auto_research.env._orch_config", lambda: {
        "compaction_enabled": True, "compaction_cache_ttl_s": {"anthropic": 60, "bad": "x"},
        "compaction_cold_min_tokens": 5_000})
    cfg = compaction_config()
    assert cfg.enabled is True and cfg.cold_min_tokens == 5_000
    assert cfg.cache_ttl_s == {"default": 300.0, "anthropic": 60.0}
    monkeypatch.setattr("auto_research.env._orch_config", lambda: {"compaction_enabled": "yes"})
    assert compaction_config().enabled is False and compaction_config().cold_min_tokens == 20_000
    # The record's bounds (user rulings 2026-12-01): read, defaulted when absent or unreadable.
    assert compaction_config()[-6:] == (40_000, 200, 20, 50, 30, 30)
    monkeypatch.setattr("auto_research.env._orch_config", lambda: {
        "compaction_record_cap_tokens": 9_000, "compaction_index_entries": "x",
        "compaction_recent_team_messages": 5, "compaction_texts_lines": 7, "view_receipt_provenance_lines": 3,
        "view_receipt_provenance_origins": 4})
    assert compaction_config()[-6:] == (9_000, 200, 5, 7, 3, 4)


def test_the_shipped_config_sets_the_records_bounds():
    import yaml

    from auto_research.config_paths import config_dir

    cfg = yaml.safe_load((config_dir() / "orchestration.yaml").read_text())
    assert (cfg["compaction_record_cap_tokens"], cfg["compaction_index_entries"],
            cfg["compaction_recent_team_messages"], cfg["compaction_texts_lines"],
            cfg["view_receipt_provenance_lines"], cfg["view_receipt_provenance_origins"]) == (40_000, 200, 20, 50, 30, 30)


def test_the_shipped_config_compacts_with_our_mechanism_only():
    import yaml

    from auto_research.config_paths import config_dir

    cfg = yaml.safe_load((config_dir() / "orchestration.yaml").read_text())
    assert cfg["compaction_enabled"] is True and "compaction_server_providers" not in cfg


def test_the_anthropic_request_carries_no_provider_compaction(monkeypatch):
    from auto_research.models.providers import anthropic as adapter

    seen = {}

    class _Client:
        def __init__(self, *a, **k):
            async def create(**request):
                seen.update(request)
                return SimpleNamespace(content=[], usage=None, stop_reason="end_turn")
            self.messages = SimpleNamespace(create=create)
            self.beta = SimpleNamespace(messages=SimpleNamespace(create=create))

    monkeypatch.setattr("anthropic.AsyncAnthropic", over_the_wire("anthropic", _Client))
    _on(monkeypatch)
    cfg = RoleModelConfig(name="w", provider="anthropic", model="claude-sonnet-5")
    asyncio.run(adapter.AnthropicProvider().call(
        [ModelMessage(role="user", content="hi")], cfg, cache_prefix=True))
    edits = (seen.get("context_management") or {}).get("edits", [])
    assert not any(str(e.get("type", "")).startswith("compact") for e in edits)
    assert not any("compact" in b for b in seen.get("betas", []))


def test_the_openai_request_carries_no_provider_compaction(monkeypatch):
    from auto_research.models.providers.openai import OpenAIProvider

    requests = []

    class _Responses:
        async def create(self, **request):
            requests.append(request)
            return SimpleNamespace(output=[], usage=None, status="completed",
                                   incomplete_details=None, output_text="")

    class _Client:
        def __init__(self, *a, **k):
            self.responses = _Responses()

    monkeypatch.setattr("openai.AsyncOpenAI", over_the_wire("openai", _Client))
    _on(monkeypatch)
    cfg = RoleModelConfig(name="w", provider="openai", model="gpt-5.6-terra")
    asyncio.run(OpenAIProvider().call([ModelMessage(role="user", content="hi")], cfg,
                                      cache_prefix=True))
    assert "context_management" not in (requests[0].get("extra_body") or {})


# -- R3: media pressure is a forced trigger on every provider ---------------------------------


class _Plots:
    """Each `plot` returns ten small figures."""

    def __init__(self, tmp_path):
        self.tmp_path, self.n = tmp_path, 0

    def tool_definitions(self):
        return [{"name": "plot", "description": "plot", "input_schema": {"type": "object"}}]

    async def execute(self, name, args):
        import hashlib
        from datetime import UTC, datetime

        from PIL import Image

        from auto_research.schemas import FigureRef

        figures = []
        for _ in range(10):
            self.n += 1
            path = self.tmp_path / f"p{self.n}.png"
            Image.new("RGB", (60, 40), (self.n % 256, 0, 0)).save(path)
            figures.append(FigureRef(path=path, caption=f"plot {self.n}", mime_type="image/png",
                                     produced_by="plot", created_at=datetime.now(UTC),
                                     sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        return ToolOutcome(text="plotted", figures=figures)


class _Plotter:
    """An Anthropic member with a 200k window (100 images per request), far from its tokens; the
    compaction fork is answered from the same script (its structured call)."""

    def __init__(self, calls):
        self.config = RoleModelConfig(name="m", provider="anthropic", model="m",
                                      context_tokens=200_000)
        self.sent: list[list] = []
        self.forks = 0
        self.script = [ModelResponse(tool_calls=[ToolCall(id=f"p{i}", name="plot")],
                                     usage=ModelUsage(input_tokens=5_000)) for i in range(calls)]
        self.script.append(ModelResponse(tool_calls=[ToolCall(id="end", name="turn_end")]))

    async def call(self, messages, **kwargs):
        if kwargs.get("schema") is not None:
            self.forks += 1
            return ModelResponse(parsed=dict(SECTIONS))
        self.sent.append(list(messages))
        return self.script.pop(0)


def _images(messages) -> int:
    from auto_research.models.providers._media import media_load

    return media_load(messages)[0]


@pytest.mark.parametrize("calls, compacted", [(9, True), (7, False)])
def test_media_near_the_image_ceiling_compacts_on_any_provider(tmp_path, monkeypatch, calls, compacted):
    from auto_research.agents.react import ReadOnlyToolProvider

    _on(monkeypatch)
    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "m.jsonl", chatter=3)
    model = _Plotter(calls)
    worker = AnalystAgent(model=model, prompt="w", monitor=monitor)
    worker.agent_key = KEY
    plots = _Plots(tmp_path)
    tools = ReadOnlyToolProvider(roots=[tmp_path], include_text_search=False,
                                 include_open_paper=False, turn_end_validator=lambda: [],
                                 extra_tools=[(plots.tool_definitions()[0],
                                               lambda args: plots.execute("plot", args))])
    asyncio.run(worker._react_loop(
        seed_messages=[ModelMessage(role="user", content="TASK")], tools=tools,
        action="analyze", cap=20, terminal_tools=frozenset({"turn_end"}),
    ))
    rows = [json.loads(line) for line in monitor.jsonl_path.read_text().splitlines()]
    triggers = [r["data"].get("trigger") for r in rows if r["event"].endswith(".compaction")]
    if compacted:
        assert model.forks == 1 and triggers == ["media"]
        assert _images(model.sent[-1]) < 80, "the request fell back under 80% of 100 images"
        (turn,) = history.turns_for(monitor.jsonl_path, KEY).values()
        assert [[history.encode_message(m) for m in c.messages] for c in turn.calls] == [
            [history.encode_message(m) for m in sent] for sent in model.sent
        ]
    else:
        assert model.forks == 0 and triggers == []
        assert _images(model.sent[-1]) == 70


def test_compaction_iterations_are_billed():
    from auto_research.models.providers.anthropic import _anthropic_usage

    usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0,
                            iterations=[{"type": "compaction", "input_tokens": 900_000,
                                         "output_tokens": 3_000},
                                        {"type": "message", "input_tokens": 10,
                                         "output_tokens": 5}])
    got = _anthropic_usage(usage)
    assert (got.input_tokens, got.output_tokens) == (900_010, 3_005)


def test_a_null_server_compaction_is_a_failure_not_a_summary():
    """The SDK: a compaction block with null content means compaction failed (a no-op)."""
    assert not compaction.has_server_compaction(
        ModelResponse(provider_parts=[{"type": "compaction", "content": None}]))
    assert compaction.has_server_compaction(
        ModelResponse(provider_parts=[{"type": "compaction", "content": "S"}]))


def test_a_thinking_binding_refusal_strips_and_retries_once(monkeypatch):
    """Ruling B6.5's safety net, through `AnthropicProvider.call`."""
    from auto_research.models.providers import anthropic as adapter

    sent = []

    class _Refusal(Exception):
        message = ("messages.1.content.0: Invalid `signature` in `thinking` block. The block is "
                   "bound to a different conversation.")

    class _Client:
        def __init__(self, *a, **k):
            async def create(**request):
                sent.append(json.loads(json.dumps(request["messages"])))
                if len(sent) == 1:
                    raise _Refusal(_Refusal.message)
                return SimpleNamespace(content=[], usage=None, stop_reason="end_turn")
            self.messages = SimpleNamespace(create=create)
            self.beta = SimpleNamespace(messages=SimpleNamespace(create=create))

    monkeypatch.setattr("anthropic.AsyncAnthropic", over_the_wire("anthropic", _Client))
    turn = ModelResponse(
        tool_calls=[ToolCall(id="c1", name="fit")],
        provider_parts=[{"type": "thinking", "thinking": "t", "signature": "S"},
                        {"type": "tool_use", "id": "c1", "name": "fit", "input": {}}],
    )
    messages = [ModelMessage(role="user", content="TASK"), turn,
                ToolResultMessage(results=[ToolResultPart(tool_call_id="c1", name="fit",
                                                          content="r")])]
    cfg = RoleModelConfig(name="w", provider="anthropic", model="claude-sonnet-5")
    out = asyncio.run(adapter.AnthropicProvider().call(messages, cfg))
    assert len(sent) == 2
    assert [b["type"] for b in sent[1][1]["content"]] == ["tool_use"]
    assert {"type": "thinking_dropped", "from_message": 1} in out.context_edits


def test_an_indexed_output_names_its_documents_and_a_short_one_its_receipt(tmp_path):
    """The transcript keeps every earlier value citable: a short output whole with its receipt,
    a result that attached a paper names it (the PDF itself leaves the indexed view)."""
    from datetime import UTC, datetime

    from auto_research.schemas import DocumentRef

    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF-1.4 p")
    import hashlib

    paper = DocumentRef(path=pdf, title="[lib:p1] Lag paper", mime_type="application/pdf",
                        created_at=datetime.now(UTC),
                        sha256=hashlib.sha256(pdf.read_bytes()).hexdigest())
    messages = [
        ModelResponse(tool_calls=[ToolCall(id="c1", name="read"), ToolCall(id="c2", name="fit")]),
        ToolResultMessage(results=[
            ToolResultPart(tool_call_id="c1", name="read", content="attached", documents=[paper]),
            ToolResultPart(tool_call_id="c2", name="fit", content="chi2 = 41.5",
                           receipt="analyst_worker_0:r3"),
        ]),
    ]
    once = history.apply_view(messages, "indexed", receipts={})
    read, fit = once[1].results
    assert not read.documents and "It attached [lib:p1] Lag paper." in read.content
    assert fit.content == "chi2 = 41.5 [analyst_worker_0:r3]"
    assert history.apply_view(once, "indexed", receipts={})[1].results[1].content == fit.content


def test_a_member_sent_the_parse_has_no_media_cut_for_document_bytes(tmp_path):
    """Z1f review: a Qwen seat is sent a paper as its local parse, so the paper's bytes never reach
    the provider and cannot trigger a media boundary; images still do."""
    from datetime import UTC, datetime

    import hashlib

    from auto_research.agents.roles import _media_trigger
    from auto_research.models.types import ModelMessage, RoleModelConfig, ToolResultMessage, ToolResultPart
    from auto_research.schemas import DocumentRef, FigureRef

    qwen = RoleModelConfig(name="q", provider="dashscope", model="fake-model")
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n" + b"p" * (12 * 1024 * 1024))  # ~16 MB encoded, over 70% of 16 MiB
    document = DocumentRef(path=pdf, title="paper", mime_type="application/pdf",
                           created_at=datetime.now(UTC), sha256=hashlib.sha256(pdf.read_bytes()).hexdigest())
    papers = [ToolResultMessage(results=[ToolResultPart(tool_call_id="c", name="open", content="ok",
                                                        documents=[document])])]
    assert _media_trigger(qwen, papers, [ModelMessage(role="user", content="task")]) is None

    png = tmp_path / "noise.png"
    from PIL import Image
    import os

    Image.frombytes("RGB", (1400, 1400), os.urandom(1400 * 1400 * 3)).save(png, format="PNG")
    figure = FigureRef(path=png, caption="c", mime_type="image/png", produced_by="t",
                       created_at=datetime.now(UTC), sha256=hashlib.sha256(png.read_bytes()).hexdigest())
    plots = [ToolResultMessage(results=[ToolResultPart(tool_call_id=f"c{i}", name="plot", content="ok",
                                                       figures=[figure])]) for i in range(2)]
    assert _media_trigger(qwen, plots, [ModelMessage(role="user", content="task")]) == "media"


def test_a_member_that_takes_no_images_has_no_media_cut_for_them(tmp_path):
    """Z1h review: a text-only member is sent no images (the sanitiser withholds them), so they
    cannot trigger its media boundary."""
    import hashlib
    from datetime import UTC, datetime

    from auto_research.agents.roles import _media_trigger
    from auto_research.models.types import ModelMessage, RoleModelConfig, ToolResultMessage, ToolResultPart
    from auto_research.schemas import FigureRef

    png = tmp_path / "f.png"
    from PIL import Image

    Image.new("RGB", (64, 64), (1, 2, 3)).save(png, format="PNG")
    figure = FigureRef(path=png, caption="c", mime_type="image/png", produced_by="t",
                       created_at=datetime.now(UTC), sha256=hashlib.sha256(png.read_bytes()).hexdigest())
    plots = [ToolResultMessage(results=[ToolResultPart(tool_call_id=f"c{i}", name="plot", content="ok",
                                                       figures=[figure])]) for i in range(500)]
    task = [ModelMessage(role="user", content="task")]
    text_only = RoleModelConfig(name="p", provider="deepseek", model="deepseek-v4-pro")
    vision = RoleModelConfig(name="f", provider="deepseek", model="deepseek-flash")
    assert _media_trigger(text_only, plots, task) is None
    assert _media_trigger(vision, plots, task) == "media"  # 500 of 600 images, past 80%

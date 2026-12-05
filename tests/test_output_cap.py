"""Row CAP: the Anthropic output cap is the documented maximum, and a tool call a response cut at its
output limit is answered as cut off, never run on what arrived.

The vendors are faked at their transport (``tests/vendor_wire.py``; Google at its client, as
``tests/test_providers.py`` does): the real SDK clients, stream accumulators and our adapters run as
production runs them. Quick tier.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from types import SimpleNamespace

import httpx2
import pytest

from auto_research.models.types import ModelMessage, RoleModelConfig, ToolCall
from tests.vendor_wire import anthropic_events, anthropic_message, patch_anthropic, patch_openai, responses_response

CUT = "cut off at the output limit"
_MESSAGES = [ModelMessage(role="user", content="hi")]
_ANTHROPIC = RoleModelConfig(name="m", provider="anthropic", model="fake-model")
_OPENAI = RoleModelConfig(name="m", provider="openai", model="fake-model")
_TOOLS = [{"name": "author_chain", "description": "d",
           "input_schema": {"type": "object", "properties": {"links": {"type": "array"}}}},
          {"name": "note", "description": "d", "input_schema": {"type": "object", "properties": {}}}]


def _anthropic(**kw):
    from auto_research.models.providers.anthropic import AnthropicProvider

    return asyncio.run(AnthropicProvider().call(_MESSAGES, _ANTHROPIC, **kw))


def _openai(**kw):
    from auto_research.models.providers.openai import OpenAIProvider

    return asyncio.run(OpenAIProvider().call(_MESSAGES, _OPENAI, **kw))


# ── the cap ─────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="row CAP: the output cap is the documented maximum, 128000")
def test_every_anthropic_request_carries_the_documented_maximum(monkeypatch):
    from auto_research.models.providers import output_limit
    from auto_research.models.providers.anthropic import MAX_TOKENS

    wire = patch_anthropic(monkeypatch, anthropic_message([{"type": "text", "text": "ok"}]))
    _anthropic()
    assert wire.body["max_tokens"] == 128000
    assert MAX_TOKENS == 128000 and output_limit(_ANTHROPIC) == 128000


def test_the_forced_compaction_line_keeps_its_20k_reserve():
    """Guard: the forced trigger reserves min(max output, 20k), so raising the cap moves nothing."""
    from auto_research.harness.context import FORCED_MARGIN_TOKENS, OUTPUT_RESERVE_TOKENS, _forced_line
    from auto_research.models.providers import output_limit

    host = SimpleNamespace(max_output=output_limit)
    assert _forced_line(host, _ANTHROPIC, 1_000_000) == 1_000_000 - 20_000 - 13_000
    assert (OUTPUT_RESERVE_TOKENS, FORCED_MARGIN_TOKENS) == (20_000, 13_000)


# ── the launch reads each member's maximum from the Models API ───────────────────────────────


def _models_api(monkeypatch, reported):
    """The Models API answering ``GET /v1/models/{id}`` with ``max_tokens`` = ``reported`` (absent when
    ``None``); a Messages call would fail the test."""
    seen: list[str] = []

    def reply(_body):
        request = wire.requests[-1]
        assert request.method == "GET" and "/v1/models/" in str(request.url), request.url
        model = str(request.url).rstrip("/").rsplit("/", 1)[-1]
        seen.append(model)
        info = {"type": "model", "id": model, "display_name": model, "created_at": "2026-01-01T00:00:00Z"}
        if reported is not None:
            info["max_tokens"] = reported
        return httpx2.Response(200, json=info)

    wire = patch_anthropic(monkeypatch, reply)
    return seen


def _check():
    from auto_research.models.providers.anthropic import check_anthropic_max_output

    result = check_anthropic_max_output()
    if inspect.isawaitable(result):
        asyncio.run(result)


@pytest.mark.xfail(strict=True, reason="row CAP: preflight anthropic_max_output reads the Models API max_tokens")
def test_the_launch_check_is_registered_after_the_capability_table():
    from auto_research.preflight import build_default_preflight

    names = build_default_preflight().names()
    assert names.index("anthropic_max_output") == names.index("member_capabilities") + 1


@pytest.mark.xfail(strict=True, reason="row CAP: preflight anthropic_max_output reads the Models API max_tokens")
def test_a_member_whose_model_allows_the_cap_passes_and_every_anthropic_model_is_asked(monkeypatch):
    from auto_research.models.registry import load_registry

    seen = _models_api(monkeypatch, 128000)
    _check()
    configured = {m.model for g in load_registry().config.roles.values() for m in g.members
                  if m.provider == "anthropic"}
    assert configured and configured <= set(seen)


@pytest.mark.xfail(strict=True, reason="row CAP: preflight anthropic_max_output refuses a lower maximum")
def test_a_member_whose_model_allows_less_than_the_cap_is_refused(monkeypatch):
    _models_api(monkeypatch, 64000)
    with pytest.raises(Exception) as caught:
        _check()
    from auto_research.preflight import PreflightWarning

    assert not isinstance(caught.value, PreflightWarning)
    assert "64000" in str(caught.value) and "128000" in str(caught.value)


@pytest.mark.xfail(strict=True, reason="row CAP: preflight anthropic_max_output warns when the field is absent")
def test_a_models_api_answer_without_the_field_is_a_warning(monkeypatch):
    from auto_research.preflight import PreflightWarning

    _models_api(monkeypatch, None)
    with pytest.raises(PreflightWarning):
        _check()


# ── a call cut at the output limit ───────────────────────────────────────────────────────────


def _cut_anthropic_events(partial: str) -> list:
    """A turn whose second tool call the output limit cut: its input streamed only as ``partial``."""
    message = anthropic_message([
        {"type": "text", "text": "filing"},
        {"type": "tool_use", "id": "tu_1", "name": "note", "input": {}},
        {"type": "tool_use", "id": "tu_2", "name": "author_chain", "input": {"links": []}},
    ], stop_reason="max_tokens")
    events = anthropic_events(message)
    last = [i for i, (name, e) in enumerate(events)
            if name == "content_block_delta" and e["index"] == 2][-1]
    events[last][1]["delta"]["partial_json"] = partial
    return events


@pytest.mark.xfail(strict=True, reason="row CAP: an Anthropic call cut at max_tokens is marked cut off")
@pytest.mark.parametrize("partial", ['{"links": [{"na', ""])
def test_an_anthropic_call_cut_at_the_output_limit_is_marked_cut_off(monkeypatch, partial):
    """F-1 (ledger ar-b6f9d331 seq 504): the cut call reached the tool as ``{}``."""
    patch_anthropic(monkeypatch, _cut_anthropic_events(partial))
    response = _anthropic(tools=_TOOLS)
    assert response.stop == "truncated"
    first, cut = response.tool_calls
    assert first.arguments_error is None  # complete before the cut: it runs
    assert CUT in (cut.arguments_error or ""), cut


def test_an_anthropic_answer_cut_in_its_text_marks_no_call(monkeypatch):
    """Guard: a cut text block after complete calls leaves every call to run."""
    message = anthropic_message([{"type": "tool_use", "id": "tu_1", "name": "note", "input": {}},
                                 {"type": "text", "text": "and then"}], stop_reason="max_tokens")
    patch_anthropic(monkeypatch, message)
    response = _anthropic(tools=_TOOLS)
    assert response.stop == "truncated" and response.tool_calls[0].arguments_error is None


def _function_call(call_id: str, name: str, arguments: str, status: str) -> dict:
    return {"type": "function_call", "id": f"fc_{call_id}", "call_id": call_id, "name": name,
            "arguments": arguments, "status": status}


@pytest.mark.xfail(strict=True, reason="row CAP: a Responses call cut at max_output_tokens is marked cut off")
@pytest.mark.parametrize("arguments", ["{}", '{"links": [{"na'])
def test_a_responses_call_cut_at_the_output_limit_is_marked_cut_off(monkeypatch, arguments):
    """An incomplete function_call item is cut off even when what arrived parses (``{}``)."""
    response = responses_response([_function_call("c1", "note", "{}", "completed"),
                                   _function_call("c2", "author_chain", arguments, "incomplete")],
                                  status="incomplete", incomplete_details={"reason": "max_output_tokens"})
    patch_openai(monkeypatch, response)
    out = _openai(tools=_TOOLS)
    assert out.stop == "truncated"
    first, cut = out.tool_calls
    assert first.arguments_error is None
    assert CUT in (cut.arguments_error or ""), cut


@pytest.mark.parametrize("leg", ["last item of a truncated response", "an item marked incomplete"])
def test_each_responses_cut_signal_marks_the_call_on_its_own(monkeypatch, leg):
    """Added after the code (row CAP mutation check): the truncated response's last item and an
    item's own ``incomplete`` status each mark the call, whichever the other says."""
    if leg == "last item of a truncated response":
        items = [_function_call("c1", "note", "{}", "completed"),
                 _function_call("c2", "author_chain", "{}", "completed")]
        response = responses_response(items, status="incomplete",
                                      incomplete_details={"reason": "max_output_tokens"})
        expected = [False, True]
    else:
        items = [_function_call("c1", "author_chain", "{}", "incomplete"),
                 _function_call("c2", "note", "{}", "completed")]
        response = responses_response(items)
        expected = [True, False]
    patch_openai(monkeypatch, response)
    out = _openai(tools=_TOOLS)
    assert [CUT in (call.arguments_error or "") for call in out.tool_calls] == expected


def _g_part(**fields):
    base = {"text": None, "thought": None, "thought_signature": None, "function_call": None,
            "function_response": None, "executable_code": None, "code_execution_result": None,
            "inline_data": None}
    merged = {**base, **fields}
    return SimpleNamespace(**merged, model_dump=lambda **_: {k: v for k, v in merged.items() if v is not None})


@pytest.mark.xfail(strict=True, reason="row CAP: a Google call cut at MAX_TOKENS is marked cut off")
def test_a_google_call_cut_at_the_output_limit_is_marked_cut_off(monkeypatch):
    from auto_research.models.providers.google import GoogleProvider

    parts = [_g_part(function_call=SimpleNamespace(name="note", args={})),
             _g_part(function_call=SimpleNamespace(name="author_chain", args={}))]
    response = SimpleNamespace(
        parsed=None, text="", function_calls=[p.function_call for p in parts],
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=parts), finish_reason="MAX_TOKENS")],
        usage_metadata=SimpleNamespace(prompt_token_count=3, candidates_token_count=1))

    class _Client:
        def __init__(self, *a, **k):
            self.aio = SimpleNamespace(models=self)

        async def generate_content(self, *, model, contents, config):
            return response

    monkeypatch.setattr("google.genai.Client", _Client)
    config = RoleModelConfig(name="g", provider="google", model="fake")
    out = asyncio.run(GoogleProvider().call(_MESSAGES, config, tools=_TOOLS))
    assert out.stop == "truncated"
    first, cut = out.tool_calls
    assert first.arguments_error is None
    assert CUT in (cut.arguments_error or ""), cut


# ── the harness answers a cut call, never runs it ───────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="row CAP: the harness answers a cut-off call as incomplete")
def test_a_cut_off_call_is_answered_as_incomplete_and_never_run():
    from auto_research.harness.loop import ToolRun, harness_answer
    from auto_research.harness.tools import Tool

    ran: list = []

    async def execute(**arguments):
        ran.append(arguments)
        return "ran"

    tool = Tool(name="author_chain", description="d", input_schema=_TOOLS[0]["input_schema"], execute=execute)
    call = ToolCall(id="c1", name="author_chain", arguments={},
                    arguments_error=f"{CUT} before its arguments were complete")
    outcome = harness_answer(ToolRun(call=call, tool=tool, arguments={}))
    assert outcome is not None and outcome.is_error and not ran
    assert "incomplete" in outcome.text and CUT in outcome.text
    assert "File at least one link" not in outcome.text
    json.dumps(outcome.text)

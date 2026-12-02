"""Opt-in live check that every chat adapter streams (``models/providers/_streaming.py``).

One streamed call per configured vendor through ``ModelHandle.call`` (the production path: key
resolution, retry, the adapter), with the vendor SDK's HTTP transport wrapped only to timestamp
each chunk of bytes as it arrives. Each cell asserts:

- events arrive while the model thinks: the longest gap between chunks stays under the silence
  limit (``model_silence_timeout_s``), so a long-thinking answer never reads as a dead connection;
- the assembled ``ModelResponse`` has the shape the non-streamed call had: the same request body,
  sent once more without ``stream`` (a plain HTTP post, answered 200), parsed by the SDK's own
  types, carries the same keys on every provider-part type both answers hold (adaptive thinking
  may think in one and not the other), and the streamed answer is non-empty.

A long-reasoning cell measures the longest silence on the wire while a model reasons at length.

The Anthropic tool-search cell also records the raw ``usage`` JSON of its call (``message_start``
and ``message_delta``) and whether ``usage.iterations`` is present (row C2's question).

Logs: ``logs/dev/m1_streaming/``. Run::

    pytest tests/test_live_streaming.py --live -s
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx2
import pytest
from dotenv import load_dotenv

from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

load_dotenv()

# Short to answer, long enough to think about.
PROMPT = ("Find the smallest prime p greater than 1000 such that (p - 1) / 4 is also a prime. "
          "Check your candidates carefully, then reply with the number alone.")

CELLS = [
    ("anthropic", "claude-sonnet-5", {"thinking": {"type": "adaptive"}}),
    ("openai", "gpt-5.6-terra", {"reasoning": {"effort": "medium"}}),
    ("deepseek", "deepseek-flash", {"reasoning": {"effort": "high"}}),
    ("zai", "glm-5.3", {"reasoning": {"effort": "high"}}),
    ("dashscope", "qwen3.8-max", {"reasoning": {"effort": "high"}}),
]


class _Timed(httpx2.AsyncBaseTransport):
    """The real transport, each response chunk timestamped and every byte kept."""

    def __init__(self, log: list[dict[str, Any]]) -> None:
        self._inner = httpx2.AsyncHTTPTransport()
        self._log = log

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        sent = time.monotonic()
        entry: dict[str, Any] = {"url": str(request.url), "body": json.loads(request.content or b"{}"),
                                 "headers": dict(request.headers), "sent": sent, "chunks": []}
        self._log.append(entry)
        response = await self._inner.handle_async_request(request)
        entry["status"] = response.status_code
        entry["encoding"] = response.headers.get("content-encoding", "")

        class _Stream(httpx2.AsyncByteStream):
            async def __aiter__(inner_self):
                async for chunk in response.stream:
                    entry["chunks"].append((time.monotonic(), chunk))
                    yield chunk

            async def aclose(inner_self):
                await response.aclose()

        return httpx2.Response(response.status_code, headers=response.headers,
                               stream=_Stream(), extensions=response.extensions)

    async def aclose(self) -> None:
        await self._inner.aclose()


def _patch_clients(monkeypatch, log: list[dict[str, Any]]) -> None:
    import anthropic
    import openai

    def timed(base: type) -> type:
        class _Client(base):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                kwargs["http_client"] = httpx2.AsyncClient(
                    transport=_Timed(log), timeout=kwargs.get("timeout"))
                super().__init__(*args, **kwargs)
        return _Client

    monkeypatch.setattr(anthropic, "AsyncAnthropic", timed(anthropic.AsyncAnthropic))
    monkeypatch.setattr(openai, "AsyncOpenAI", timed(openai.AsyncOpenAI))


def _gaps(entry: dict[str, Any]) -> dict[str, float]:
    stamps = [entry["sent"], *(at for at, _ in entry["chunks"])]
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    return {"first_byte_s": round(gaps[0], 2) if gaps else -1.0,
            "max_gap_s": round(max(gaps), 2) if gaps else -1.0,
            "total_s": round(stamps[-1] - stamps[0], 2), "chunks": len(entry["chunks"])}


def _sse_events(entry: dict[str, Any]) -> list[dict[str, Any]]:
    import zlib

    raw_bytes = b"".join(chunk for _, chunk in entry["chunks"])
    if entry.get("encoding") in ("gzip", "deflate"):  # the bytes as the wire carried them
        raw_bytes = zlib.decompressobj(zlib.MAX_WBITS | 32).decompress(raw_bytes)
    raw = raw_bytes.decode()
    events = []
    for line in raw.splitlines():
        if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
            try:
                events.append(json.loads(line[5:]))
            except json.JSONDecodeError:
                pass
    return events


def _shape(parts: list[dict[str, Any]]) -> list[tuple[str, tuple[str, ...]]]:
    return [(str(p.get("type")), tuple(sorted(p))) for p in parts]


def _unstreamed(provider_name: str, entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The same body, sent without ``stream``; its parts as the adapter would have carried them."""
    body = {k: v for k, v in entry["body"].items() if k != "stream"}
    headers = {k: v for k, v in entry["headers"].items()
               if k.lower() not in ("content-length", "accept", "x-stainless-helper-method",
                                    "x-stainless-stream-helper", "accept-encoding")}
    reply = httpx2.post(entry["url"], json=body, headers=headers, timeout=600)
    assert reply.status_code == 200, (reply.status_code, reply.text[:500])
    data = reply.json()
    if provider_name == "anthropic":
        from anthropic.types import Message

        from auto_research.models.providers.anthropic import _block_to_dict

        from anthropic._models import construct_type as anthropic_construct

        # Parsed as the SDK parses a reply (lenient), not as a strict validator would.
        return [_block_to_dict(block)
                for block in anthropic_construct(type_=Message, value=data).content]
    from openai._models import construct_type
    from openai.types.responses import Response

    from auto_research.models.providers._responses import _UNCARRIED_ITEM_TYPES, _as_input_item

    return [_as_input_item(item) for item in construct_type(type_=Response, value=data).output
            if getattr(item, "type", None) not in _UNCARRIED_ITEM_TYPES]


def _handle(provider_name: str, model: str, parameters: dict):
    from auto_research.models.providers import provider_for
    from auto_research.models.types import ModelHandle, RoleModelConfig

    config = RoleModelConfig(name=f"stream_{provider_name}", provider=provider_name, model=model,
                             parameters=parameters)
    return ModelHandle(role="live_probe", config=config, provider=provider_for(provider_name))


def _record(stem: str, record: dict[str, Any]) -> None:
    path = dev_log_path("m1_streaming", stem, ".json")
    path.write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
    print(f"[live] {stem}: {json.dumps({k: v for k, v in record.items() if k != 'usage_raw'}, default=str)[:1500]}")


@pytest.mark.parametrize("provider_name,model,parameters", CELLS,
                         ids=[f"{p}:{m}" for p, m, _ in CELLS])
def test_live_a_thinking_call_streams(monkeypatch, provider_name, model, parameters):
    from auto_research.env import model_call_timeouts
    from auto_research.models.types import ModelMessage

    log: list[dict[str, Any]] = []
    _patch_clients(monkeypatch, log)
    response = asyncio.run(_handle(provider_name, model, parameters).call(
        [ModelMessage(role="user", content=PROMPT)]))
    entry = log[-1]
    timing = _gaps(entry)
    events = _sse_events(entry)
    old_parts = _unstreamed(provider_name, entry)
    record = {
        "provider": provider_name, "model": model, "timing": timing,
        "events": len(events), "event_types": sorted({str(e.get("type")) for e in events}),
        "content": response.content, "stop": response.stop, "usage": response.usage.model_dump(),
        "streamed_shape": _shape(response.provider_parts), "unstreamed_shape": _shape(old_parts),
    }
    _record(f"{provider_name}_{model}", record)
    assert response.content.strip(), "the streamed answer is empty"
    assert timing["max_gap_s"] < model_call_timeouts().silence_s, timing
    # Adaptive thinking may think in one call and not the other, so the part types compared are
    # those both answers hold: each carries the same keys either way.
    streamed, unstreamed = dict(record["streamed_shape"]), dict(record["unstreamed_shape"])
    common = set(streamed) & set(unstreamed)
    assert {t: streamed[t] for t in common} == {t: unstreamed[t] for t in common}, record


LONG_PROMPT = ("Compute the sum of the decimal digits of 3**400 by hand, no tools: carry out the "
               "full multiplication, verify it twice, then reply with the number alone.")


@pytest.mark.parametrize("provider_name,model,parameters", [
    ("openai", "gpt-5.6-terra", {"reasoning": {"effort": "high"}}),
    ("anthropic", "claude-sonnet-5", {"thinking": {"type": "adaptive"}}),
], ids=["openai:gpt-5.6-terra", "anthropic:claude-sonnet-5"])
def test_live_a_long_reasoning_call_keeps_its_stream_alive(monkeypatch, provider_name, model,
                                                           parameters):
    """A call that reasons for a long time: the longest silence on the wire stays under the
    silence limit (does the vendor send anything while it reasons?). One attempt only, so a
    silence past the limit is reported, never retried."""
    from auto_research.env import ProviderRetryPolicy, model_call_timeouts
    from auto_research.models.types import ModelMessage

    monkeypatch.setattr("auto_research.models.retry.provider_retry_policy",
                        lambda: ProviderRetryPolicy(max_retries=0, base_cooldown_s=1.0,
                                                    max_cooldown_s=1.0))
    log: list[dict[str, Any]] = []
    _patch_clients(monkeypatch, log)
    error = None
    try:
        response = asyncio.run(_handle(provider_name, model, parameters).call(
            [ModelMessage(role="user", content=LONG_PROMPT)]))
    except Exception as exc:  # noqa: BLE001 — the timing is the record either way
        response, error = None, f"{type(exc).__name__}: {exc}"[:500]
    entry = log[-1]
    record = {"provider": provider_name, "model": model, "timing": _gaps(entry),
              "event_types": sorted({str(e.get("type")) for e in _sse_events(entry)}),
              "error": error, "content": response.content if response else None,
              "usage": response.usage.model_dump() if response else None}
    _record(f"long_{provider_name}_{model}", record)
    assert error is None, record
    assert record["timing"]["max_gap_s"] < model_call_timeouts().silence_s, record


def test_live_anthropic_tool_search_usage(monkeypatch):
    """A call that runs tool search (a server-side pass before the answer): its stream assembles,
    and its raw usage is recorded with whether ``usage.iterations`` arrives."""
    from auto_research.env import ToolSearchConfig
    from auto_research.models.types import ModelMessage

    monkeypatch.setattr(
        "auto_research.models.providers.anthropic.tool_search_config",
        lambda: ToolSearchConfig(enabled=True, anthropic_tool="tool_search_tool_bm25_20251119",
                                 openai_tool="tool_search"))
    names = ["convert_celsius_to_fahrenheit", "count_words", "reverse_string", "list_primes",
             "measure_string_length"]
    tools = [{"name": name, "description": name.replace("_", " ").capitalize() + ".",
              "input_schema": {"type": "object", "properties": {"value": {"type": "string"}},
                               "required": ["value"]},
              "defer_loading": True} for name in names]
    tools.append({"name": "ask_human", "description": "Ask the human a question.",
                  "input_schema": {"type": "object", "properties": {"q": {"type": "string"}},
                                   "required": ["q"]}})
    log: list[dict[str, Any]] = []
    _patch_clients(monkeypatch, log)
    response = asyncio.run(_handle("anthropic", "claude-sonnet-5", {"thinking": {"type": "adaptive"}}).call(
        [ModelMessage(role="user", content="Convert 21.5 degrees Celsius to Fahrenheit with the tool "
                                           "made for it. Find the tool first, then call it.")],
        tools=tools))
    entry = log[-1]
    events = _sse_events(entry)
    usage_raw = [e.get("message", {}).get("usage") if e.get("type") == "message_start" else e.get("usage")
                 for e in events if e.get("type") in ("message_start", "message_delta")]
    iterations = [u.get("iterations") for u in usage_raw if isinstance(u, dict) and "iterations" in u]
    final_usage = getattr(response.raw, "usage", None)
    record = {
        "timing": _gaps(entry), "parts": [p.get("type") for p in response.provider_parts],
        "tool_calls": [c.name for c in response.tool_calls], "usage_raw": usage_raw,
        "iterations_present": bool(iterations), "iterations": iterations,
        "final_usage_iterations": getattr(final_usage, "iterations", None),
        "usage": response.usage.model_dump(),
    }
    _record("anthropic_tool_search_usage", record)
    print(f"[live] raw usage: {json.dumps(usage_raw, default=str)}")
    assert "server_tool_use" in record["parts"], record
    if iterations:  # kept on the final usage, as the adapter promises
        assert record["final_usage_iterations"] is not None


def test_live_qwen4_max_is_reachable():
    """One plain call to ``qwen4-max`` on the configured DashScope host and key. The adapter is
    called directly: the model has no capability-table entry yet, which ``ModelHandle.call``
    requires."""
    from auto_research.models.providers.dashscope import DashscopeProvider
    from auto_research.models.types import ModelMessage, RoleModelConfig

    log_record: dict[str, Any] = {"model": "qwen4-max"}
    try:
        response = asyncio.run(DashscopeProvider().call(
            [ModelMessage(role="user", content="Reply with the single word ok.")],
            RoleModelConfig(name="probe", provider="dashscope", model="qwen4-max")))
        log_record.update(ok=True, content=response.content, usage=response.usage.model_dump())
    except Exception as exc:  # noqa: BLE001 — the outcome is the record
        log_record.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:2000])
    _record("dashscope_qwen4_max_probe", log_record)
    assert log_record["ok"], log_record

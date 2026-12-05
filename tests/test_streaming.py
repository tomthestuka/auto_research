"""Every chat adapter streams (``models/providers/_streaming.py``): what the stream itself decides.

The vendor is faked at its HTTP transport (``tests/vendor_wire.py``): the real SDK client, its
stream accumulator and our adapter run as production runs them. Held here: a stream that ends
before its terminal event, an error event inside a stream that opened with 200, the per-attempt
backstop, the silence limit (a real local server that stops sending), the client closed after
every call, the retry policy's verdict on each, and the output cap that is no member's parameter.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time

import httpx2
import pytest
from pydantic import ValidationError

from auto_research.env import ModelCallTimeouts
from auto_research.models.providers import output_limit
from auto_research.models.providers._streaming import (
    AttemptTimeout,
    StreamErrorEvent,
    StreamInterrupted,
)
from auto_research.models.providers.anthropic import MAX_TOKENS, AnthropicProvider
from auto_research.models.providers.openai import OpenAIProvider
from auto_research.models.retry import is_transient_provider_error
from auto_research.models.types import ModelMessage, RoleModelConfig
from tests.vendor_wire import (
    sse,
    anthropic_events,
    anthropic_message,
    openai_client,
    anthropic_client,
    patch_anthropic,
    patch_openai,
    responses_events,
    responses_response,
    Wire,
)

_MESSAGES = [ModelMessage(role="user", content="hi")]
_ANTHROPIC = RoleModelConfig(name="m", provider="anthropic", model="fake-model")
_OPENAI = RoleModelConfig(name="m", provider="openai", model="fake-model")
_TEXT = anthropic_message([{"type": "text", "text": "ok"}])
_RESPONSE = responses_response([{"type": "message", "id": "m1", "role": "assistant",
                                 "status": "completed",
                                 "content": [{"type": "output_text", "text": "ok",
                                              "annotations": []}]}])


def _limits(monkeypatch, silence_s: float = 30.0, attempt_s: float = 60.0) -> None:
    monkeypatch.setattr("auto_research.env.model_call_timeouts",
                        lambda: ModelCallTimeouts(silence_s=silence_s, attempt_s=attempt_s))


def _anthropic(**kw):
    return asyncio.run(AnthropicProvider().call(_MESSAGES, _ANTHROPIC, **kw))


def _openai(**kw):
    return asyncio.run(OpenAIProvider().call(_MESSAGES, _OPENAI, **kw))


# ── the stream's end ─────────────────────────────────────────────────────────────────────────


def test_an_anthropic_stream_that_ends_before_message_stop_is_a_dropped_connection(monkeypatch):
    """"If the server closes the connection in mid-stream, the stream ends with no error. Check
    that a `message_stop` event arrived": a cut answer is never returned as a short one."""
    patch_anthropic(monkeypatch, anthropic_events(_TEXT)[:-1])
    with pytest.raises(StreamInterrupted) as caught:
        _anthropic()
    assert is_transient_provider_error(caught.value, "anthropic")


def test_a_responses_stream_that_ends_before_its_terminal_event_is_a_dropped_connection(monkeypatch):
    patch_openai(monkeypatch, responses_events(_RESPONSE)[:-1])
    with pytest.raises(StreamInterrupted) as caught:
        _openai()
    assert is_transient_provider_error(caught.value, "openai")


def test_the_whole_stream_assembles_into_the_response(monkeypatch):
    """Thinking, text and a tool call streamed as deltas come back as one turn, the request
    carrying the output cap and asking for a stream."""
    message = anthropic_message([
        {"type": "thinking", "thinking": "let me see", "signature": "sig"},
        {"type": "text", "text": "calling"},
        {"type": "tool_use", "id": "tu_1", "name": "t", "input": {"a": [1, 2]}},
    ], stop_reason="tool_use", usage={"cache_read_input_tokens": 5})
    wire = patch_anthropic(monkeypatch, message)
    tools = [{"name": "t", "description": "d", "input_schema": {"type": "object", "properties": {}}}]
    response = _anthropic(tools=tools)
    assert [p["type"] for p in response.provider_parts] == ["thinking", "text", "tool_use"]
    assert response.provider_parts[0]["thinking"] == "let me see"
    assert response.provider_parts[0]["signature"] == "sig"
    assert response.content == "calling" and response.tool_calls[0].arguments == {"a": [1, 2]}
    assert response.stop == "tool_use" and response.usage.cache_read_tokens == 5
    assert wire.body["stream"] is True and wire.body["max_tokens"] == MAX_TOKENS


def test_an_incomplete_response_is_returned_with_its_status(monkeypatch):
    """`response.incomplete` holds the whole response, as the unstreamed call returned it: the
    caller reads its truncation."""
    incomplete = {**_RESPONSE, "status": "incomplete",
                  "incomplete_details": {"reason": "max_output_tokens"}}
    patch_openai(monkeypatch, incomplete)
    response = _openai()
    assert response.stop == "truncated" and response.content == "ok"


def test_a_terminal_event_without_its_output_takes_the_items_the_stream_delivered(monkeypatch):
    events = responses_events(_RESPONSE)
    name, terminal = events[-1]
    events[-1] = (name, {**terminal, "response": {**terminal["response"], "output": []}})
    patch_openai(monkeypatch, events)
    assert _openai().content == "ok"


def test_anthropic_iterations_on_message_delta_are_kept_on_the_final_usage(monkeypatch):
    """A server-side tool loop reports per-pass usage on ``message_delta``'s ``usage.iterations``;
    the non-beta accumulator copies only the fields it types, so the adapter keeps it."""
    events = anthropic_events(_TEXT)
    iterations = [{"type": "message", "input_tokens": 3, "output_tokens": 1},
                  {"type": "message", "input_tokens": 9, "output_tokens": 6}]
    for _, data in events:
        if data["type"] == "message_delta":
            data["usage"] = {**data["usage"], "iterations": iterations}
    patch_anthropic(monkeypatch, events)
    response = _anthropic()
    kept = response.raw.usage.iterations
    assert [(step["input_tokens"] if isinstance(step, dict) else step.input_tokens)
            for step in kept] == [3, 9]


def test_anthropic_size_is_message_starts_usage_and_the_final_usage_is_billed(monkeypatch):
    """A server-side tool loop (tool search) makes ``message_delta``'s cumulative usage sum every
    pass: the request's size is ``message_start``'s (input + cache read + cache write), the final
    usage billing only. The numbers are the live probe's (Sonnet 5, 2026-12-02)."""
    message = anthropic_message([{"type": "text", "text": "ok"}], usage={
        "input_tokens": 4, "output_tokens": 203, "cache_read_input_tokens": 12_804,
        "cache_creation_input_tokens": 1_944})
    events = anthropic_events(message)
    events[0][1]["message"]["usage"] = {"input_tokens": 2, "output_tokens": 8,
                                        "cache_read_input_tokens": 5_642,
                                        "cache_creation_input_tokens": 1_520}
    patch_anthropic(monkeypatch, events)
    response = _anthropic()
    assert response.prompt_tokens == response.prompt_size() == 7_164
    assert (response.usage.input_tokens, response.usage.cache_read_tokens,
            response.usage.cache_write_tokens, response.usage.output_tokens) == (4, 12_804, 1_944, 203)


def test_a_responses_size_is_its_one_pass_usage(monkeypatch):
    """No Responses adapter sets ``prompt_tokens``: the size is the usage's prompt classes, which sum
    back to the total ``input_tokens`` (one pass, measured with hosted tool search, 2026-12-02)."""
    patch_openai(monkeypatch, responses_response(_RESPONSE["output"], usage={
        "input_tokens": 5_584, "output_tokens": 163,
        "input_tokens_details": {"cached_tokens": 5_244}}))
    response = _openai()
    assert response.prompt_tokens is None and response.prompt_size() == 5_584


# ── an error inside the stream ───────────────────────────────────────────────────────────────


def _anthropic_error(kind: str) -> list:
    events = anthropic_events(_TEXT)[:3]
    return [*events, ("error", {"type": "error", "error": {"type": kind, "message": "nope"}})]


@pytest.mark.parametrize("kind,status,transient", [
    ("overloaded_error", 529, True), ("api_error", 500, True),
    ("invalid_request_error", 400, False),
])
def test_an_anthropic_error_event_carries_its_documented_status(monkeypatch, kind, status, transient):
    """"during periods of high usage, you might receive an `overloaded_error`, which would normally
    correspond to an HTTP 529 in a non-streaming context": the SDK raises it with the stream's
    200, the adapter with its type's status."""
    patch_anthropic(monkeypatch, _anthropic_error(kind))
    with pytest.raises(StreamErrorEvent) as caught:
        _anthropic()
    assert caught.value.status_code == status and caught.value.type == kind
    assert is_transient_provider_error(caught.value, "anthropic") is transient


def test_an_anthropic_rate_limit_event_is_key_scoped(monkeypatch):
    from auto_research.models.retry import is_key_scoped_provider_error

    patch_anthropic(monkeypatch, _anthropic_error("rate_limit_error"))
    with pytest.raises(StreamErrorEvent) as caught:
        _anthropic()
    assert is_key_scoped_provider_error(caught.value, "anthropic")


@pytest.mark.parametrize("nested", [False, True], ids=["flat", "nested"])
@pytest.mark.parametrize("code,status,transient", [
    ("server_error", 500, True), ("rate_limit_exceeded", 429, True), ("invalid_prompt", None, False),
])
def test_a_responses_error_event_carries_its_codes_status(monkeypatch, nested, code, status, transient):
    """An ``error`` event inside the stream, flat or with its data nesting an ``error`` object
    (which the SDK raises as a bare ``APIError`` before the adapter reads it): both carry the
    status its code stands for."""
    error = ({"type": "error", "sequence_number": 1, "error": {"code": code, "message": "nope"}}
             if nested else
             {"type": "error", "sequence_number": 1, "code": code, "message": "nope", "param": None})
    patch_openai(monkeypatch, [*responses_events(_RESPONSE)[:1], ("error", error)])
    with pytest.raises(StreamErrorEvent) as caught:
        _openai()
    assert caught.value.status_code == status and caught.value.code == code
    assert is_transient_provider_error(caught.value, "openai") is transient


def test_a_failed_response_is_returned_as_the_unstreamed_call_returned_it(monkeypatch):
    """``response.failed`` holds the whole response: returned, its status read as a ``transient``
    stop by its callers, whatever code the vendor put on it (Alibaba's throttle among them)."""
    failed = {**_RESPONSE, "status": "failed", "output": [], "error": {
        "code": "ServiceUnavailable", "message": "<503> Too many requests, throttled"}}
    events = responses_events(_RESPONSE)[:1]
    events.append(("response.failed", {"type": "response.failed", "sequence_number": 1,
                                       "response": failed}))
    patch_openai(monkeypatch, events)
    assert _openai().stop == "transient"


# ── time limits ──────────────────────────────────────────────────────────────────────────────


def test_an_attempt_past_its_backstop_ends_with_a_transient_timeout(monkeypatch):
    _limits(monkeypatch, silence_s=30.0, attempt_s=0.2)

    async def slow(body):
        await asyncio.sleep(20)
        return _TEXT

    patch_anthropic(monkeypatch, slow)
    started = time.monotonic()
    with pytest.raises(AttemptTimeout) as caught:
        _anthropic()
    assert time.monotonic() - started < 8  # the reply it cut takes 20 s
    assert is_transient_provider_error(caught.value, "anthropic")


class _Stalling:
    """A local HTTP server that sends the stream's headers and first event, then nothing."""

    def __init__(self, first: bytes) -> None:
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen()
        self.url = f"http://127.0.0.1:{self._sock.getsockname()[1]}"
        self._first = first
        self._held: list[socket.socket] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            self._held.append(conn)
            conn.recv(1 << 20)
            conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n"
                         b"transfer-encoding: chunked\r\n\r\n"
                         + f"{len(self._first):x}\r\n".encode() + self._first + b"\r\n")

    def close(self) -> None:
        self._sock.close()
        for conn in self._held:
            conn.close()


@pytest.mark.slow
@pytest.mark.parametrize("vendor", ["anthropic", "openai"])
def test_a_stream_silent_past_the_limit_ends_with_a_transient_timeout(monkeypatch, vendor):
    """No byte for ``model_silence_timeout_s`` is a dead connection: the real HTTP client times
    the read out (a socket that stops sending), the retry policy waits it out."""
    import anthropic
    import openai

    _limits(monkeypatch, silence_s=0.3, attempt_s=30.0)
    first = (b"event: message_start\ndata: " + __import__("json").dumps(
        anthropic_events(_TEXT)[0][1]).encode() + b"\n\n") if vendor == "anthropic" else (
        b"data: " + __import__("json").dumps(responses_events(_RESPONSE)[0][1]).encode() + b"\n\n")
    server = _Stalling(first)
    try:
        if vendor == "anthropic":
            monkeypatch.setattr(anthropic, "AsyncAnthropic", _at(anthropic.AsyncAnthropic, server.url))
            call = lambda: _anthropic()  # noqa: E731
        else:
            monkeypatch.setattr(openai, "AsyncOpenAI", _at(openai.AsyncOpenAI, server.url + "/v1"))
            call = lambda: _openai()  # noqa: E731
        started = time.monotonic()
        with pytest.raises(Exception) as caught:
            call()
        assert time.monotonic() - started < 2
        assert is_transient_provider_error(caught.value, vendor), repr(caught.value)
        if vendor == "anthropic":  # `message_start` arrived: its usage rides the timeout
            assert caught.value.billed_usage.input_tokens == 11
    finally:
        server.close()


def _at(base: type, url: str) -> type:
    class _Client(base):
        def __init__(self, *args, **kwargs):
            kwargs["base_url"] = url
            kwargs["api_key"] = kwargs.get("api_key") or "test-key"
            kwargs["max_retries"] = 0
            super().__init__(*args, **kwargs)
    return _Client


# ── the client ───────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("vendor", ["anthropic", "openai"])
@pytest.mark.parametrize("fails", [False, True], ids=["answers", "fails"])
def test_every_client_is_closed_after_its_call(monkeypatch, vendor, fails):
    import anthropic
    import openai

    closed: list[str] = []
    reply = httpx2.Response(400, json={"type": "error", "error": {
        "type": "invalid_request_error", "message": "no"}}) if fails else None
    if vendor == "anthropic":
        base = anthropic_client(Wire(reply or _TEXT, anthropic_events))
    else:
        base = openai_client(Wire(reply or _RESPONSE, responses_events))

    class _Closing(base):
        async def close(self):
            closed.append("closed")
            await super().close()

    target = (anthropic, "AsyncAnthropic") if vendor == "anthropic" else (openai, "AsyncOpenAI")
    monkeypatch.setattr(*target, _Closing)
    call = _anthropic if vendor == "anthropic" else _openai
    if fails:
        with pytest.raises(Exception):
            call()
    else:
        call()
    assert closed == ["closed"]


# ── the retry policy and the output cap ──────────────────────────────────────────────────────


def test_a_stalled_transport_error_of_either_http_library_is_transient():
    import httpx

    request = httpx2.Request("POST", "https://example.invalid")
    assert is_transient_provider_error(httpx2.ReadTimeout("silent", request=request))
    assert is_transient_provider_error(httpx.ReadTimeout("silent"))
    assert not is_transient_provider_error(StreamErrorEvent("x", status_code=None))


@pytest.mark.parametrize("name", ["max_tokens", "max_output_tokens", "stream"])
def test_a_member_cannot_set_a_parameter_the_adapter_owns(name):
    with pytest.raises(ValidationError, match="set by the provider adapter"):
        RoleModelConfig(name="m", provider="anthropic", model="x", parameters={name: 1})


def test_the_output_cap_is_the_adapters():
    assert output_limit(_ANTHROPIC) == MAX_TOKENS == 128000
    assert output_limit(_OPENAI) is None


# ── round 2 (rulings 2026-12-02) ─────────────────────────────────────────────────────────────


def test_an_attempt_cut_by_the_backstop_is_retried_at_most_once():
    """A call that ran past its backstop once is retried once, never ``provider_retry_max`` times;
    a silence timeout keeps the normal policy."""
    from auto_research.env import ProviderRetryPolicy
    from auto_research.models.retry import call_with_transient_retry

    policy = ProviderRetryPolicy(max_retries=5, base_cooldown_s=1.0, max_cooldown_s=1.0)

    async def no_sleep(_seconds: float) -> None:
        return None

    def calls_until_raise(error: BaseException) -> int:
        made = 0

        async def attempt():
            nonlocal made
            made += 1
            raise error

        with pytest.raises(type(error)):
            asyncio.run(call_with_transient_retry(attempt, describe="t", policy=policy,
                                                  sleep=no_sleep))
        return made

    request = httpx2.Request("POST", "https://example.invalid")
    assert calls_until_raise(AttemptTimeout("cut")) == 2
    assert calls_until_raise(httpx2.ReadTimeout("silent", request=request)) == 6


class _Ledger:
    """The run's monitor, as the cost meter writes to it."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    async def record(self, team, event, *, level, summary, data=None):
        self.rows.append({"event": event, "summary": summary, "data": data})


def _metered(call):
    """Run ``call`` with a cost meter installed, as a run does; its ``cost.call`` rows."""
    from auto_research.observability.costs import install_cost_meter

    ledger = _Ledger()

    async def go():
        install_cost_meter(run_id="r", monitor=ledger)
        try:
            await call()
        except Exception as exc:  # noqa: BLE001 — the failure is the case under test
            return exc
        return None

    return asyncio.run(go()), [row["data"] for row in ledger.rows if row["event"] == "cost.call"]


def _handle(config):
    from auto_research.models.providers import provider_for
    from auto_research.models.types import ModelHandle

    return ModelHandle(role="analyst", config=config, provider=provider_for(config.provider))


def _no_retry(monkeypatch):
    from auto_research.env import ProviderRetryPolicy

    monkeypatch.setattr("auto_research.models.retry.provider_retry_policy",
                        lambda: ProviderRetryPolicy(max_retries=0, base_cooldown_s=0.0,
                                                    max_cooldown_s=0.0))


def test_a_stream_that_fails_after_it_started_books_what_it_reported(monkeypatch):
    """An error event after ``message_start``: the input the stream reported is booked on the
    ledger, marked as a failed attempt."""
    _no_retry(monkeypatch)
    patch_anthropic(monkeypatch, _anthropic_error("overloaded_error"))
    error, rows = _metered(lambda: _handle(_ANTHROPIC).call(_MESSAGES))
    assert isinstance(error, StreamErrorEvent)
    (row,) = rows
    assert row["failed_attempt"] is True and row["input_tokens"] == 11


def test_an_attempt_cut_by_the_backstop_books_what_its_stream_reported(monkeypatch):
    """The stream starts, then goes quiet past the backstop (silence limit not reached): the
    attempt is cut and billed what ``message_start`` reported."""
    _no_retry(monkeypatch)
    _limits(monkeypatch, silence_s=30.0, attempt_s=0.3)
    start = sse(anthropic_events(_TEXT)[:2])

    async def body():
        yield start
        await asyncio.sleep(5)

    patch_anthropic(monkeypatch, httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, content=body()))
    error, rows = _metered(lambda: _handle(_ANTHROPIC).call(_MESSAGES))
    assert isinstance(error, AttemptTimeout)
    (row,) = rows
    assert row["failed_attempt"] is True and row["input_tokens"] == 11


def test_a_responses_stream_that_fails_before_its_terminal_event_books_nothing(monkeypatch):
    """The dialect reports usage on its terminal event only (``response.created`` carries
    ``usage: null``), so an attempt that fails before it has nothing to book (a residual)."""
    _no_retry(monkeypatch)
    error = {"type": "error", "sequence_number": 1, "code": "server_error", "message": "nope",
             "param": None}
    patch_openai(monkeypatch, [*responses_events(_RESPONSE)[:1], ("error", error)])
    raised, rows = _metered(lambda: _handle(_OPENAI).call(_MESSAGES))
    assert isinstance(raised, StreamErrorEvent) and rows == []


def test_a_structured_answer_that_does_not_parse_books_its_whole_usage(monkeypatch):
    """The answer is parsed after ``message_stop``, so a reply that is not the schema is billed
    the output the final ``message_delta`` reports, as a failed attempt; the parse error is the
    one the SDK's parse raised."""
    from pydantic import BaseModel, ValidationError

    class _Verdict(BaseModel):
        accepted: bool

    _no_retry(monkeypatch)
    patch_anthropic(monkeypatch, anthropic_message([{"type": "text", "text": "not json"}],
                                                   stop_reason="max_tokens",
                                                   usage={"output_tokens": 21000}))
    raised, rows = _metered(lambda: _handle(_ANTHROPIC).call(_MESSAGES, schema=_Verdict))
    assert isinstance(raised, ValidationError)
    (row,) = rows
    assert row["failed_attempt"] is True and row["output_tokens"] == 21000


def test_a_structured_answer_rides_as_the_sdks_own_output_format(monkeypatch):
    from pydantic import BaseModel

    from auto_research.models.providers.anthropic import output_format

    class _Verdict(BaseModel):
        accepted: bool

    wire = patch_anthropic(monkeypatch, anthropic_message([{"type": "text",
                                                            "text": '{"accepted": true}'}]))
    assert _anthropic(schema=_Verdict).parsed == {"accepted": True}
    assert wire.body["output_config"]["format"] == output_format(_Verdict)


def test_a_request_refused_before_its_stream_books_nothing(monkeypatch):
    _no_retry(monkeypatch)
    patch_anthropic(monkeypatch, httpx2.Response(400, json={"type": "error", "error": {
        "type": "invalid_request_error", "message": "no"}}))
    error, rows = _metered(lambda: _handle(_ANTHROPIC).call(_MESSAGES))
    assert error is not None and rows == []


def test_a_completed_call_is_booked_as_no_failed_attempt(monkeypatch):
    patch_anthropic(monkeypatch, _TEXT)
    error, rows = _metered(lambda: _handle(_ANTHROPIC).call(_MESSAGES))
    assert error is None and [row["failed_attempt"] for row in rows] == [False]


def test_the_anthropic_client_leaves_every_retry_to_the_retry_policy(monkeypatch):
    wire = patch_anthropic(monkeypatch, _TEXT)
    _anthropic()
    assert wire.inits[-1]["max_retries"] == 0


@pytest.mark.slow
def test_importing_litellm_loads_no_env_file(tmp_path):
    """litellm's import loads a `.env` unless its mode is PRODUCTION; production sets the mode
    before its first import (``observability.prices.litellm``), so only ``env.py`` loads our keys."""
    from tests.fresh_interpreter import run_blocks

    block = """
import os
import dotenv
os.environ.pop("LITELLM_MODE", None)
loads = []
dotenv.load_dotenv = lambda *a, **k: loads.append(1) or False
from auto_research.observability import prices
prices.litellm()
out = {"loads": len(loads), "mode": os.environ.get("LITELLM_MODE")}
"""
    (result,) = run_blocks([block], cwd=tmp_path)
    assert result == {"loads": 0, "mode": "PRODUCTION"}


# ── round 3 (main's rulings D1, D3, F3) ─────────────────────────────────────────────────────


def test_a_child_past_its_backstop_is_read_as_its_limit_never_a_passing_fault():
    from auto_research.harness.loop import UnitTurnFailed
    from auto_research.models.providers._streaming import within_attempt
    from auto_research.units.spawn import failure_reading

    async def slow():
        await asyncio.sleep(5)

    with pytest.raises(AttemptTimeout) as cut:
        asyncio.run(within_attempt(0.05, slow))
    reading = failure_reading(UnitTurnFailed("x", agent="a", action="analyze", cause=cut.value,
                                             provider="anthropic"))
    assert "ran past its 0.05-second limit" in reading and "likely to run as long again" in reading
    assert "network" not in reading and "may clear" not in reading
    assert "15-minute" in str(AttemptTimeout("the call ran past its 15-minute limit"))
    from auto_research.models.providers._streaming import _span

    assert _span(900) == "15-minute"


class _Asked(Exception):
    """A vendor error whose HTTP response names a wait."""

    def __init__(self, headers: dict[str, str]) -> None:
        super().__init__("429")
        self.status_code = 429
        self.response = httpx2.Response(429, headers=headers)


@pytest.mark.parametrize("headers,expected", [
    ({"retry-after": "7"}, 7.0),
    ({"retry-after-ms": "2500"}, 2.5),
    ({"retry-after": "9999"}, 30.0),
], ids=["seconds", "milliseconds", "capped"])
def test_a_vendors_retry_after_is_the_cooldown(headers, expected):
    """The SDKs' own retries are off, so the policy honours a vendor's `retry-after` in their
    place, capped at the configured ceiling."""
    from auto_research.env import ProviderRetryPolicy
    from auto_research.models.retry import call_with_transient_retry

    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    made = 0

    async def attempt():
        nonlocal made
        made += 1
        if made == 1:
            raise _Asked(headers)
        return "ok"

    policy = ProviderRetryPolicy(max_retries=3, base_cooldown_s=1.0, max_cooldown_s=30.0)
    assert asyncio.run(call_with_transient_retry(attempt, describe="t", policy=policy,
                                                 sleep=sleep)) == "ok"
    assert waits == [expected]


def test_without_a_retry_after_the_configured_cooldown_applies():
    from auto_research.models.retry import retry_after_s

    assert retry_after_s(_Asked({})) is None and retry_after_s(ValueError("x")) is None
    assert retry_after_s(_Asked({"retry-after": "soon"})) is None

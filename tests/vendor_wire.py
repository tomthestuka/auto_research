"""The vendors' wire, faked at the HTTP transport: the real SDK client streams a scripted answer.

Every chat adapter streams (``models/providers/_streaming.py``), so a test that fakes a vendor fakes
only its network: the official SDK client (``anthropic.AsyncAnthropic``, ``openai.AsyncOpenAI``)
is built as production builds it, with its constructor arguments, its HTTP transport an
``httpx2.MockTransport`` that records each request and answers with the server-sent events the
vendor documents. The SDK's own stream accumulator, our adapter's event handling and its
extraction all run unchanged.

Two ways in:

- :func:`patch_anthropic` / :func:`patch_openai`: every call answered from ``reply`` (the final
  ``Message`` / ``Response`` as a dict, :func:`anthropic_message` / :func:`responses_response`; a
  callable from the request body to one; a list of ``(event, data)`` pairs sent as they are; an
  ``httpx2.Response`` for an HTTP error; an exception the transport raises).
- :func:`over_the_wire`: a test's scripted vendor, an object shaped like the SDK client
  (``.messages.create/parse``, ``.beta.messages…``, ``.responses.create``) whose methods return what
  the vendor answers (a ``SimpleNamespace`` or dict) and receive the request body; it is built with
  the constructor arguments the adapter passed, and its answer is serialised into the vendor's
  stream. An exception carrying ``status_code`` becomes that HTTP error, any other a 400 naming it.

The event sequences follow the vendors' documentation: Anthropic's ``message_start``,
``content_block_start`` / ``_delta`` / ``_stop`` per block, ``message_delta`` (stop reason,
cumulative usage), ``message_stop`` (platform.claude.com/docs/en/build-with-claude/streaming,
"Event types"); the Responses dialect's ``response.created``, ``response.output_item.added`` /
``.done`` per item and ``response.completed`` (or ``response.incomplete``) holding the response.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx2

Reply = dict[str, Any] | list[tuple[str | None, dict[str, Any]]] | httpx2.Response | BaseException


# ── what the vendors send ────────────────────────────────────────────────────────────────────


def anthropic_message(content: list[dict[str, Any]], *, stop_reason: str = "end_turn",
                      usage: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    """A Messages API ``Message`` as the API returns it."""
    return {
        "id": "msg_fake", "type": "message", "role": "assistant", "model": "fake-model",
        "content": content, "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 11, "output_tokens": 7, **(usage or {})}, **extra,
    }


def anthropic_events(message: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """``message`` as the documented event sequence, a ``ping`` after the start."""
    usage = dict(message.get("usage") or {})
    start = {**message, "content": [], "stop_reason": None,
             "usage": {**usage, "output_tokens": 1}}
    start.pop("context_management", None)
    events: list[tuple[str, dict[str, Any]]] = [
        ("message_start", {"type": "message_start", "message": start}),
        ("ping", {"type": "ping"}),
    ]
    for index, block in enumerate(message.get("content") or []):
        btype = block.get("type")
        deltas: list[dict[str, Any]] = []
        opened = dict(block)
        if btype == "text":
            opened["text"] = ""
            deltas.append({"type": "text_delta", "text": block.get("text", "")})
        elif btype == "thinking":
            opened["thinking"], opened["signature"] = "", ""
            deltas.append({"type": "thinking_delta", "thinking": block.get("thinking", "")})
            deltas.append({"type": "signature_delta", "signature": block.get("signature", "")})
        elif btype in ("tool_use", "server_tool_use"):
            opened["input"] = {}
            deltas.append({"type": "input_json_delta",
                           "partial_json": json.dumps(block.get("input") or {})})
        events.append(("content_block_start", {"type": "content_block_start", "index": index,
                                               "content_block": opened}))
        events += [("content_block_delta", {"type": "content_block_delta", "index": index,
                                            "delta": delta}) for delta in deltas]
        events.append(("content_block_stop", {"type": "content_block_stop", "index": index}))
    delta = {"type": "message_delta",
             "delta": {"stop_reason": message.get("stop_reason"), "stop_sequence": None},
             "usage": usage}
    if message.get("context_management") is not None:
        delta["context_management"] = message["context_management"]
    events.append(("message_delta", delta))
    events.append(("message_stop", {"type": "message_stop"}))
    return events


def responses_response(output: list[dict[str, Any]], *, status: str = "completed",
                       usage: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    """A Responses API ``Response`` as the API returns it."""
    return {
        "id": "resp_fake", "object": "response", "created_at": 0, "model": "fake-model",
        "status": status, "output": output, "parallel_tool_calls": True, "tool_choice": "auto",
        "tools": [], "incomplete_details": None, "error": None,
        "usage": _responses_usage(usage), **extra,
    }


def responses_events(response: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """``response`` as the dialect's event sequence."""
    seq = iter(range(100_000))
    # Usage arrives on the terminal event only: `response.created` carries `usage: null`.
    opened = {**response, "status": "in_progress", "output": [], "usage": None}
    events = [("response.created", {"type": "response.created", "sequence_number": next(seq),
                                    "response": opened})]
    for index, item in enumerate(response.get("output") or []):
        events.append(("response.output_item.added", {
            "type": "response.output_item.added", "sequence_number": next(seq),
            "output_index": index, "item": item}))
        events.append(("response.output_item.done", {
            "type": "response.output_item.done", "sequence_number": next(seq),
            "output_index": index, "item": item}))
    terminal = ("response.incomplete" if response.get("status") == "incomplete"
                else "response.completed")
    events.append((terminal, {"type": terminal, "sequence_number": next(seq), "response": response}))
    return events


def sse(events: list[tuple[str | None, dict[str, Any]]]) -> bytes:
    """Server-sent events on the wire."""
    lines = []
    for name, data in events:
        if name is not None:
            lines.append(f"event: {name}")
        lines.append(f"data: {json.dumps(data)}")
        lines.append("")
    return ("\n".join(lines) + "\n").encode()


def _stream(events: list[tuple[str | None, dict[str, Any]]]) -> httpx2.Response:
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=sse(events))


# ── a script's answer, as the vendor would send it ──────────────────────────────────────────


def plain(value: Any) -> Any:
    """A ``SimpleNamespace`` / pydantic / dict tree as JSON-able data."""
    if callable(getattr(value, "model_dump", None)) and not isinstance(value, type):
        # A script's item that states its whole wire shape (a pydantic model, or a namespace
        # carrying a `model_dump` of the real item).
        return plain(value.model_dump(mode="json"))
    if isinstance(value, SimpleNamespace):
        return {k: plain(v) for k, v in vars(value).items() if not callable(v)}
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def _responses_usage(usage: Any) -> dict[str, Any]:
    usage = plain(usage) or {}
    usage = {"input_tokens": 0, "output_tokens": 0, **usage}
    usage.setdefault("total_tokens", usage["input_tokens"] + usage["output_tokens"])
    usage.setdefault("input_tokens_details", {"cached_tokens": 0})
    usage.setdefault("output_tokens_details", {"reasoning_tokens": 0})
    return usage


def wire_response(answer: Any) -> dict[str, Any]:
    """A script's Responses answer as the response the vendor sends: its ``output_text`` (a
    property of the real object) becomes the message item it is read from."""
    data = plain(answer)
    output = list(data.pop("output", None) or [])
    text = data.pop("output_text", None)
    if text and not any(item.get("type") == "message" for item in output):
        output.append({"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                       "content": [{"type": "output_text", "text": text, "annotations": []}]})
    for n, item in enumerate(output):
        if item.get("type") == "function_call":
            item.setdefault("call_id", f"call_{n}")
            if not isinstance(item.get("arguments"), str):
                item["arguments"] = json.dumps(item.get("arguments") or {})
    usage = data.pop("usage", None)
    return responses_response(output, usage=usage, **data)


def wire_message(answer: Any) -> dict[str, Any]:
    """A script's Anthropic answer as the ``Message`` the vendor sends."""
    data = plain(answer)
    data.pop("parsed_output", None)
    content = [{k: v for k, v in block.items() if k != "parsed_output"}
               for block in data.pop("content", None) or []]
    usage = data.pop("usage", None) or {}
    stop = data.pop("stop_reason", None) or (
        "tool_use" if any(b.get("type") == "tool_use" for b in content) else "end_turn")
    return anthropic_message(content, stop_reason=stop, usage=usage, **data)


def _http_error(exc: BaseException) -> httpx2.Response | None:
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        return None
    body = getattr(exc, "body", None)
    if not isinstance(body, dict):
        body = {"type": "error", "error": {"type": getattr(exc, "type", None) or "api_error",
                                           "message": str(getattr(exc, "message", None) or exc)}}
    return httpx2.Response(status, json=body)


# ── the clients ──────────────────────────────────────────────────────────────────────────────


class Wire:
    """One vendor's network: records each request (``requests``, ``bodies``) and each client the
    adapter built (``inits``: its constructor arguments), and answers each request from
    ``reply``."""

    def __init__(self, reply: Callable[..., Any] | Reply,
                 events: Callable[[dict[str, Any]], list] | None = None) -> None:
        self._reply = reply
        self._events = events
        self.requests: list[httpx2.Request] = []
        self.bodies: list[dict[str, Any]] = []
        self.inits: list[dict[str, Any]] = []

    @property
    def body(self) -> dict[str, Any]:
        """The last request's JSON body."""
        return self.bodies[-1]

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content or b"{}")
        self.requests.append(request)
        self.bodies.append(body)
        reply = self._reply(body) if callable(self._reply) else self._reply
        if inspect.isawaitable(reply):
            reply = await reply
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, httpx2.Response):
            return reply
        return _stream(reply if isinstance(reply, list) else self._events(reply))


def _client(base: type, wire: Wire, key: str) -> type:
    class _Client(base):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            wire.inits.append(dict(kwargs))
            if kwargs.get("api_key") is None:
                kwargs["api_key"] = key
            kwargs["http_client"] = httpx2.AsyncClient(transport=httpx2.MockTransport(wire.handle))
            super().__init__(*args, **kwargs)

    return _Client


def _sdk_class(sdk: str) -> type:
    """The SDK's own client class, from its defining module: never a class a test patched over
    the package's name."""
    if sdk == "anthropic":
        from anthropic._client import AsyncAnthropic

        return AsyncAnthropic
    from openai._client import AsyncOpenAI

    return AsyncOpenAI


def anthropic_client(wire: Wire) -> type:
    """``anthropic.AsyncAnthropic`` whose transport is ``wire``."""
    return _client(_sdk_class("anthropic"), wire, "test-key")


def openai_client(wire: Wire) -> type:
    """``openai.AsyncOpenAI`` whose transport is ``wire``."""
    return _client(_sdk_class("openai"), wire, "test-key")


def patch_anthropic(monkeypatch: Any, reply: Callable | Reply) -> Wire:
    """Answer every Anthropic call in this test from ``reply``; the :class:`Wire` holds the
    requests."""
    wire = Wire(reply, anthropic_events)
    monkeypatch.setattr("anthropic.AsyncAnthropic", anthropic_client(wire))
    return wire


def patch_openai(monkeypatch: Any, reply: Callable | Reply) -> Wire:
    """Answer every Responses call in this test from ``reply``; the :class:`Wire` holds the
    requests."""
    wire = Wire(reply, responses_events)
    monkeypatch.setattr("openai.AsyncOpenAI", openai_client(wire))
    return wire


def over_the_wire(sdk: str, script: type) -> type:
    """The SDK client (``sdk`` "anthropic" or "openai") whose network is ``script``: an object
    built per client with the adapter's constructor arguments, shaped like the SDK client, whose
    methods take the request body and return the vendor's answer.

    Anthropic: ``script.beta.messages`` for a beta request (an ``anthropic-beta`` header, given
    back as ``betas``), else ``script.messages``; ``parse`` when the body asks for a
    structured answer (``output_config.format``) and the script has one, else ``create``.
    Responses: ``script.responses.create``.
    """
    async def answer(fake: Any, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content or b"{}")
        try:
            if sdk == "anthropic":
                beta = bool(request.headers.get("anthropic-beta")) or request.url.params.get("beta") == "true"
                kw = dict(body)
                if request.headers.get("anthropic-beta"):
                    kw["betas"] = request.headers["anthropic-beta"].split(",")
                space = fake.beta.messages if beta else fake.messages
                method = (space.parse if (body.get("output_config") or {}).get("format")
                          and hasattr(space, "parse") else space.create)
                result = method(**kw)
            else:
                result = fake.responses.create(**body)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:  # noqa: BLE001 — what the script raised is sent as an HTTP error
            # A script's own fault is a 400 naming it, never a transport failure the SDK and the
            # retry policy would wait out.
            return _http_error(exc) or httpx2.Response(400, json={"type": "error", "error": {
                "type": "invalid_request_error", "message": f"{type(exc).__name__}: {exc}"}})
        if isinstance(result, httpx2.Response):
            return result
        if sdk == "anthropic":
            return _stream(anthropic_events(wire_message(result)))
        return _stream(responses_events(wire_response(result)))

    base = _sdk_class(sdk)

    class _Client(base):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            fake = script(*args, **kwargs)
            if kwargs.get("api_key") is None:
                kwargs["api_key"] = "test-key"
            kwargs["http_client"] = httpx2.AsyncClient(
                transport=httpx2.MockTransport(lambda request: answer(fake, request)))
            super().__init__(*args, **kwargs)

    _Client.__name__ = f"{script.__name__}OverTheWire"
    return _Client

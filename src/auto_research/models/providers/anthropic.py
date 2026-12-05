"""Anthropic provider adapter."""

import base64
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from pydantic import BaseModel

from auto_research.env import context_editing_config, tool_search_config
from auto_research.models.keys import ANTHROPIC, active_key
from auto_research.models.providers._json import usage_json
from auto_research.models.providers._tool_search import anthropic_search_tool_name
from auto_research.models.providers._media import (
    MediaLimits,
    MediaPlan,
    caption_with_note,
    nonmedia_weight,
    plan_for_call,
)
from auto_research.models.types import (
    ConversationMessage,
    ModelMessage,
    ModelResponse,
    ModelUsage,
    RoleModelConfig,
    ToolCall,
    ToolResultMessage,
    ToolResultPart,
    CUT_OFF_ARGUMENTS,
    REFUSED_TURN_ARGUMENTS,
    stop_from_anthropic,
)
from auto_research.models.providers._streaming import (
    StreamErrorEvent,
    StreamInterrupted,
    bill_partial,
    timeouts,
    within_attempt,
)
from auto_research.schemas import DocumentRef, FigureRef


MAX_TOKENS = 128000
"""The output cap every Anthropic request carries. The Messages API requires ``max_tokens``
("The maximum number of tokens to generate before stopping … Required",
platform.claude.com/docs/en/api/messages/create), so this is the one output cap in the system; it
bounds thinking and the answer together. It is the documented maximum of the configured models
("Max output 128K tokens" for Claude Fable 5, Opus 5 and Sonnet 5,
platform.claude.com/docs/en/about-claude/models/overview); preflight ``anthropic_max_output``
refuses a member whose model the Models API reports a lower ``max_tokens`` for
(:func:`check_anthropic_max_output`). Read by this adapter, the claude-agent-sdk runtime
(``CLAUDE_CODE_MAX_OUTPUT_TOKENS``) and compaction's output reserve
(``providers.output_limit``); a member's ``parameters`` cannot set it (``RoleModelConfig``)."""

#: The HTTP status each Anthropic error type stands for (platform.claude.com/docs/en/api/errors,
#: "HTTP errors"), so an ``error`` event inside a stream that opened with 200 is classified as the
#: same error before the stream would be: "during periods of high usage, you might receive an
#: `overloaded_error`, which would normally correspond to an HTTP 529 in a non-streaming context"
#: (.../build-with-claude/streaming, "Error events"). The SDK raises such an event as an
#: `APIStatusError` carrying the stream's 200 ("An error event in a stream | `APIStatusError`").
_ERROR_STATUS = {
    "invalid_request_error": 400,
    "authentication_error": 401,
    "billing_error": 402,
    "permission_error": 403,
    "not_found_error": 404,
    "conflict_error": 409,
    "request_too_large": 413,
    "rate_limit_error": 429,
    "api_error": 500,
    "timeout_error": 504,
    "overloaded_error": 529,
}



def _block_to_dict(block: Any) -> dict[str, Any]:
    """Best-effort plain-dict view of an SDK content block (for verbatim replay)."""
    for attr in ("model_dump", "to_dict", "dict"):
        dumper = getattr(block, attr, None)
        if callable(dumper):
            try:
                return dict(dumper(mode="json") if attr == "model_dump" else dumper())
            except TypeError:
                try:
                    return dict(dumper())
                except Exception:  # noqa: BLE001 — fall through to the generic path
                    pass
            except Exception:  # noqa: BLE001
                pass
    if isinstance(block, dict):
        return dict(block)
    return {"type": getattr(block, "type", None)}


#: Block types that represent a **provider-executed** call and can be left pending.
#: `server_tool_use` covers every Anthropic server tool (web search, web fetch, code execution and
#: its bash/editor sub-tools, advisor, tool search); `mcp_tool_use` is the MCP connector's
#: equivalent, which the vendor documents as behaving identically. `mcp_tool_use` is unreachable
#: today (we never send `mcp_servers`) and is listed anyway: it is one entry, and the docs bind it.
_PENDING_CALL_TYPES = frozenset({"server_tool_use", "mcp_tool_use"})


def _has_unresolved_server_tool(provider_parts: list[dict[str, Any]]) -> bool:
    """Does this turn hold a server-tool call with no result block? (A1)

    Anthropic documents both the state and how to detect it: *"There is no other marker. Detect
    the state by looking for a `server_tool_use` block whose `id` has no matching result block in
    the response. An `mcp_tool_use` block from the MCP connector behaves the same way."*
    (platform.claude.com/docs/en/agents-and-tools/tool-use/server-tools, repeated on
    .../build-with-claude/handling-stop-reasons).

    Three choices, each avoiding a way of getting this wrong:

    * **Pair by `tool_use_id`, never by position.** One measured turn holds seven server calls in
      interleaved groups — the server-side loop runs several rounds inside one assistant turn —
      so "the result follows its call" is false in real traffic.
    * **No allowlist of result-block types.** The result type is per-tool and the set grows
      (`web_search_tool_result`, `web_fetch_tool_result`, `code_execution_tool_result`,
      `bash_code_execution_tool_result`, `text_editor_code_execution_tool_result`,
      `tool_search_tool_result`, `advisor_tool_result`, `mcp_tool_result`). Matching structurally
      on *any* block carrying `tool_use_id` is safe because only `tool_use`/`server_tool_use`
      carry `id` and only result blocks carry `tool_use_id`.
    * **Match on block `type`, never on tool name.** Our own *client* tools are named
      `web_search` and `web_fetch`, colliding with Anthropic's server tools of the same names.

    Scope is one assistant turn. When a pair legitimately spans two responses the vendor does not
    repeat the call block in the second, so a lone result block answers nobody in that turn and
    correctly reads `False` — this scans calls, not results.

    **Fails closed**: a pending-call block whose `id` is missing or not a string reads `True`.
    `_block_to_dict`'s last-resort branch drops `id`, and a wrong hold costs one iteration where
    the opposite error cost a run.
    """
    resolved = {
        block["tool_use_id"]
        for block in provider_parts
        if isinstance(block, dict) and isinstance(block.get("tool_use_id"), str)
    }
    return any(
        block.get("type") in _PENDING_CALL_TYPES
        and not (isinstance(block.get("id"), str) and block["id"] in resolved)
        for block in provider_parts
        if isinstance(block, dict)
    )


# Anthropic's documented media limits (platform.claude.com/docs/en/build-with-claude/vision,
# "Request limits"; .../pdf-support). Enforced per request by `_media.plan_for_call`, the only
# place that sees every image in the conversation at once.
_LIMITS = MediaLimits(
    # "Claude supports JPEG, PNG, GIF, and WebP images".
    image_mimes=frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"}),
    doc_mimes=frozenset({"application/pdf", "text/plain"}),
    # Quotes re-read 2026-11-04. "100 for each request on the API, for models with a 200k-token
    # context window / 600 for each request on the API, for all other models" (`_limits_for`).
    max_images=100,
    # "If a single API request contains more than 20 images, a stricter per-image dimension limit
    # applies … Images exceeding the stricter limit are rejected with an `invalid_request_error`
    # whose message … states the current limit in pixels. To stay under the limit on all
    # platforms, either resize each image so that neither dimension exceeds 3,000 px". Held at
    # 2000, stricter than the page: run 8c75990e was refused for a 2677x1554 figure in a request of
    # more than 20 image blocks, under 3,000, and the page says the limit in force is the one the
    # error states.
    strict_block_threshold=20,
    strict_max_edge=2000,
    # "The maximum dimensions for each image are 8000x8000 px."
    max_edge=8000,
    # "10 MB (base64-encoded) on the Claude API and Claude Models on Google Cloud (Google managed)":
    # compared on the encoded size, as stated, and in decimal megabytes, the stricter reading.
    max_image_encoded_bytes=10_000_000,
    # "Maximum request size | 128 MB on the first-party Claude API" (pdf-support; vision: "The
    # limit is 128 MB on the first-party Claude API") — the ceiling for the whole payload, in
    # decimal megabytes (the stricter reading; this adapter calls the first-party API).
    max_request_bytes=128_000_000,
    # "Maximum pages per request | 600 (100 when the request's context window is under 1M tokens)".
    max_pdf_pages=100,
)


def _limits_for(config: RoleModelConfig) -> MediaLimits:
    """The ceilings that depend on the member's window, from its declared ``context_tokens``.

    Images: *"100 for each request on the API, for models with a 200k-token context window / 600
    for each request on the API, for all other models"* (platform.claude.com/docs/en/
    build-with-claude/vision, "Request limits"). PDF pages: *"600 (100 when the request's context
    window is under 1M tokens)"* (.../pdf-support). An undeclared window keeps the smaller ceilings.
    """
    from auto_research.observability.costs import context_window_for

    window = context_window_for(config) or 0
    return replace(
        _LIMITS,
        max_images=600 if window > 200_000 else _LIMITS.max_images,
        max_pdf_pages=600 if window >= 1_000_000 else _LIMITS.max_pdf_pages,
    )


async def check_anthropic_max_output() -> None:
    """Launch preflight ``anthropic_max_output``: every configured Anthropic member's model allows
    :data:`MAX_TOKENS`, as the vendor reports it.

    Only members on our own harness are asked (review R3): the claude-agent-sdk CLI lowers
    ``CLAUDE_CODE_MAX_OUTPUT_TOKENS`` above a model's cap to the cap itself
    (code.claude.com/docs/en/env-vars), and a member signed in by login holds no key. Each distinct
    (model, key) is asked once through the Models API, ``GET /v1/models/{model_id}``, with the
    member's own key (``models.keys.resolve_key``), whose ``ModelInfo.max_tokens`` is the model's
    maximum output (platform.claude.com/docs/en/api/models), under ``models.retry``'s transient
    retries and within ``media_probe.PROBE_TIMEOUT_S``, retries included. A lower maximum, an
    error, or no answer within the bound refuses the launch, naming each member on that model; an
    answer without the field is a :class:`~auto_research.preflight.PreflightWarning` (unproven,
    not refused). The client is looked up on the ``anthropic`` module at call time and closed.
    """
    import asyncio

    import anthropic

    from auto_research.models import media_probe
    from auto_research.models.keys import env_var_names, resolve_key
    from auto_research.models.registry import load_registry
    from auto_research.models.retry import call_with_transient_retry
    from auto_research.preflight import PreflightWarning

    members: dict[tuple[str, str], list[str]] = {}
    for role, group in sorted(load_registry().config.roles.items()):
        for member in group.members:
            if member.provider == ANTHROPIC and member.runtime == "auto_research":
                key, _ = resolve_key(ANTHROPIC, member.key_env or env_var_names(ANTHROPIC)[0])
                members.setdefault((member.model, key), []).append(
                    f"role {role}, member {member.name}")
    if not members:
        return
    bound = media_probe.PROBE_TIMEOUT_S

    async def ask(model: str, key: str) -> Any:
        async with anthropic.AsyncAnthropic(api_key=key or None, max_retries=0) as client:
            return await call_with_transient_retry(
                lambda: client.models.retrieve(model), describe=f"Models API {model}",
                provider=ANTHROPIC)

    async def bounded(model: str, key: str) -> Any:
        try:
            return await asyncio.wait_for(ask(model, key), timeout=bound)
        except TimeoutError:
            return f"the Models API did not answer within {bound} s, retries included"
        except Exception as exc:  # noqa: BLE001 — the vendor's error is the finding, named below
            return f"the Models API answered {type(exc).__name__}: {str(exc)[:300]}"

    answers = await asyncio.gather(*(bounded(model, key) for model, key in members))
    refused: list[str] = []
    unreported: list[str] = []
    for ((model, _), users), info in zip(members.items(), answers):
        if isinstance(info, str):
            refused.append(f"model {model} ({'; '.join(users)}): {info}")
            continue
        reported = getattr(info, "max_tokens", None)
        if reported is None:
            unreported.append(f"model {model} ({'; '.join(users)})")
        elif reported < MAX_TOKENS:
            refused.extend(f"{user}: model {model} allows at most {reported} output tokens, "
                           f"below the adapter's cap of {MAX_TOKENS}" for user in users)
    if refused:
        raise RuntimeError("; ".join(refused))
    if unreported:
        raise PreflightWarning(
            "the Models API reports no max_tokens for " + "; ".join(unreported)
            + f", so the adapter's cap of {MAX_TOKENS} output tokens is unproven for it")


class AnthropicProvider:
    """Thin adapter around Anthropic messages.

    A ``schema`` request uses Anthropic's **native structured output** via
    ``output_config.format`` (``output_format``): the SDK transforms the Pydantic
    model into a strict ``json_schema`` output format (dropping unsupported
    keywords, inlining ``$defs``, forcing ``additionalProperties:false``) and
    constrains the model to emit conforming JSON, then validates it into an
    instance. We return that instance as a plain dict in ``ModelResponse.parsed``
    for parity with the OpenAI/Google adapters.

    A ``tools`` request is native function calling on the same stream; a request may
    declare ``schema`` and ``tools`` together, and the model then either calls a tool or
    emits the structured answer.

    ``text`` and ``tool_use`` blocks are read into typed fields as views for the harness, but
    **every** block the model authored — those two plus ``thinking``, the tool-search discovery
    pair, whatever Anthropic adds next — is carried verbatim on
    ``ModelResponse.provider_parts``, which is what :func:`_assistant_blocks` replays.
    ``messages`` may interleave prior
    ``ModelResponse`` / ``ToolResultMessage`` turns so a ReAct loop can replay its
    trajectory. ``cache_prefix`` sets Anthropic-native
    ``cache_control: ephemeral`` breakpoints on the stable prefix (the last system
    block, which also caches the tool defs that render before it; or the last tool
    when there is no system) and on the rolling conversation tail.
    """

    async def call(
        self,
        messages: Sequence[ConversationMessage],
        config: RoleModelConfig,
        *,
        schema: type[BaseModel] | None = None,
        tools: Sequence[Mapping[str, Any]] | None = None,
        tool_choice: str = "auto",
        images: Sequence[FigureRef] = (),
        documents: Sequence[DocumentRef] = (),
        cache_prefix: bool = False,
    ) -> ModelResponse:
        """Call Anthropic and normalize the response."""

        from anthropic import AsyncAnthropic

        params = dict(config.parameters)
        # One media plan for the WHOLE request: the count/dimension/payload rules are defined over
        # everything the request carries, and this is the only point that sees all of it (§stateless).
        # The media budget is the request ceiling MINUS everything else this request
        # carries: Anthropic's limits are "on the entire request payload, including any
        # other content sent alongside PDFs" (.../build-with-claude/pdf-support).
        plan = plan_for_call(
            messages, images, documents, _limits_for(config),
            reserved_bytes=nonmedia_weight(messages, tools=tools),
        )
        system, provider_messages = _to_anthropic_messages(messages, plan)

        # Documents (e.g. PDFs the reviewer opens) go at the FRONT — a stable position
        # right after the system prompt — and grow append-only across a ReAct loop, so
        # each document is cache-written once and cache-read (~0.1x) on every later turn.
        # Re-sending them at the END (after a conversation that grows in the middle) breaks
        # the cache prefix right after `system` and re-bills every document each turn.
        # The cache breakpoint on the last document block, plus the stable [system + docs]
        # prefix, is what lets Anthropic serve the prior documents from cache as new ones
        # accumulate. (Anthropic prompt-caching: prefix match, ≤4 breakpoints, 20-block
        # lookback — the front position also keeps docs inside that lookback window.)
        if documents:
            document_blocks: list[dict[str, Any]] = []
            for document in documents:
                resolved = plan.resolve(document)
                if resolved.dropped:
                    # Withheld, never silent: the model is told which document it is missing and
                    # why, so it cites from metadata rather than reasoning as if it had read it.
                    document_blocks.append({"type": "text", "text": resolved.note or ""})
                    continue
                if resolved.note:  # sent, but changed since its receipt (F26): say so
                    document_blocks.append({"type": "text", "text": resolved.note})
                document_blocks.append(
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": resolved.mime,
                            "data": resolved.b64(),
                        },
                    }
                )
            if cache_prefix and document_blocks:
                document_blocks[-1]["cache_control"] = {"type": "ephemeral"}
            if document_blocks:
                provider_messages.insert(0, {"role": "user", "content": document_blocks})

        # Cross-agent figures (peer plots, a worker's figures the reviewer must see) have no
        # tool-turn in *this* conversation to attach to, so they ride this call-time channel —
        # a caption block then the image block, at the end. (Figures a tool produced *this*
        # loop instead live inline at their tool-result turn; see `_to_anthropic_messages`.)
        if images:
            image_content: list[dict[str, Any]] = []
            for figure in images:
                image_content.extend(_figure_blocks(figure, plan))
            provider_messages.append({"role": "user", "content": image_content})

        system_param = _system_param(system, cache_prefix)
        if cache_prefix:
            _mark_last_block_cacheable(provider_messages)

        # Provider-native context editing (Anthropic beta): on the cache_prefix paths — the
        # ReAct tool loop and the terminal report call — clear the oldest tool RESULTS
        # server-side once the request crosses the token trigger, keeping the last N. This is
        # a context-window pressure valve for long loops (with prompt caching, raw history is
        # cheap and any clear breaks the cached prefix, so clear_at_least amortizes it). Routed
        # through the beta.messages namespace only when active, so every other call stays
        # byte-identical to before. Live-verified 2026-07-28.
        ctx_cfg = context_editing_config()
        use_ctx_edit = cache_prefix and ctx_cfg.enabled
        ctx_extra: dict[str, Any] = {}
        if use_ctx_edit:
            ctx_extra["betas"] = [ctx_cfg.beta_header]
            clear_edit: dict[str, Any] = {
                "type": ctx_cfg.strategy,
                "trigger": {"type": "input_tokens", "value": ctx_cfg.trigger_tokens},
                "keep": {"type": "tool_uses", "value": ctx_cfg.keep_tool_uses},
                "clear_at_least": {
                    "type": "input_tokens",
                    "value": ctx_cfg.clear_at_least_tokens,
                },
            }
            # B5. `clear_tool_inputs`: "Controls whether the tool call parameters are cleared along
            # with the tool results" (default false); `exclude_tools`: "List of tool names whose
            # tool uses and results should never be cleared"
            # (platform.claude.com/docs/en/build-with-claude/context-editing). Only names this
            # request declares are listed, plus the tool-search tool when one is sent.
            if ctx_cfg.clear_tool_inputs:
                clear_edit["clear_tool_inputs"] = True
            declared = {t["name"] for t in (tools or ())}
            excluded = [name for name in dict.fromkeys(ctx_cfg.exclude_tools) if name in declared]
            ts_now = tool_search_config()
            if ts_now.enabled and any(t.get("defer_loading") for t in (tools or ())):
                excluded.append(anthropic_search_tool_name(ts_now.anthropic_tool))
            if excluded:
                clear_edit["exclude_tools"] = excluded
            ctx_extra["context_management"] = {"edits": [clear_edit]}

        # Provider server compaction is off (B5b, user ruling 2026-11-19): the runtime compacts on
        # its own, one mechanism for every vendor (`harness.context`).

        # ONE request, built from whatever the caller gave us. `schema` and `tools` are
        # independent: declaring both lets a terminal compose keep its tool declarations while
        # `tool_choice={"type": "none"}` forbids calling them, so the trajectory's `tool_use`
        # blocks always resolve against declared tools. The schema rides as the stream's
        # `output_config.format` and is parsed after the stream (`_parsed`, as `messages.parse`
        # did); the request and the extraction are the same either way. Live-verified 2026-08-06:
        # `parse` accepts `tools` + `tool_choice` + `thinking` in one call.
        request: dict[str, Any] = {
            "model": config.model,
            "max_tokens": MAX_TOKENS,
            "messages": provider_messages,
            **params,
        }
        if system is not None:
            request["system"] = system_param
        if tools is not None:
            ts_cfg = tool_search_config()
            tool_defs = []
            for tool in tools:
                entry = tool_entry(tool)
                # Deferred tools stay out of the system-prompt prefix; Claude pulls one in
                # via the search tool, which appends a ``tool_reference`` inline in the
                # conversation, so the cached prefix is untouched. Live-verified 2026-07-28: the
                # expanded definition falls inside the conversation cache breakpoint too.
                if ts_cfg.enabled and tool.get("defer_loading"):
                    entry["defer_loading"] = True
                tool_defs.append(entry)
            if ts_cfg.enabled and any(t.get("defer_loading") for t in tool_defs):
                # Anthropic requires ≥1 non-deferred tool; the harness tools are it.
                tool_defs.append({
                    "type": ts_cfg.anthropic_tool,
                    "name": anthropic_search_tool_name(ts_cfg.anthropic_tool),
                })
            # When there is no system block to carry the breakpoint, cache the tool
            # defs directly (they render first, so this caches the whole prefix). The
            # breakpoint must land on a NON-deferred tool: a deferred tool carrying
            # ``cache_control`` is a 400, since it is not part of the prefix being cached.
            if cache_prefix and system is None and tool_defs:
                resident = [t for t in tool_defs if not t.get("defer_loading")]
                if resident:
                    resident[-1]["cache_control"] = {"type": "ephemeral"}
            request["tools"] = tool_defs
            request["tool_choice"] = _tool_choice_block(tool_choice)

        silence_s, attempt_s = timeouts()
        # The key is read from the pool rather than left to the SDK's own environment
        # lookup, because a key-scoped failure (rate limit, spent balance) rotates the live
        # key mid-run and the SDK resolves `ANTHROPIC_API_KEY` once per client. `None` means
        # no key is configured here, which hands resolution back to the SDK unchanged.
        # `timeout` is the silence limit: the SDK applies it to every phase, so a stream that
        # sends nothing for that long (no event, no `ping`) raises a transient timeout. The SDK's
        # own retries are off (`max_retries=0`), so `models.retry` is the only owner of retries
        # (user ruling 2026-12-02). The client is closed when the call ends.
        async with AsyncAnthropic(api_key=active_key(ANTHROPIC), timeout=silence_s,
                                  max_retries=0) as client:
            # beta.messages accepts betas + context_management; its stream accumulates the same
            # content/usage shape, so the extraction below is identical on either namespace.
            messages_api = client.beta.messages if ctx_extra else client.messages
            # The schema rides as `output_config.format`, the SDK's own transform of it (what its
            # `output_format=` sends); the answer is parsed after `message_stop` (`_parsed`), so
            # an answer that fails to parse is billed its whole usage, which only the final
            # `message_delta` carries (the SDK's stream parse raises at the text block's end).
            parse = ({"output_config": {**dict(request.get("output_config") or {}),
                                        "format": dict(output_format(schema))}}
                     if schema is not None else {})

            async def send() -> tuple[Any, int | None]:
                seen: dict[str, Any] = {}
                try:
                    message = await within_attempt(attempt_s, lambda: _stream(
                        messages_api, {**request, **ctx_extra, **parse}, seen))
                    return message, seen.get("prompt_tokens")
                except Exception as exc:
                    # A stream that started bills what it reported, booked as a failed attempt.
                    if "usage" in seen:
                        bill_partial(exc, _anthropic_usage(seen["usage"]))
                    raise

            dropped_from: int | None = None
            try:
                response, prompt_tokens = await send()
            except Exception as exc:  # noqa: BLE001 — only the binding refusal is handled here
                dropped_from = _thinking_binding_refusal(exc)
                if dropped_from is None:
                    raise
                # Safety net (human ruling B6.5): a thinking block "bound to a different
                # conversation" (preserved thinking's prefix check, Claude Fable 5.1 / Opus 5.5 /
                # Sonnet 5.5 / Haiku 5.5) is removed from the failing message to the end, and the
                # request is sent once more. Removal from the end is valid: "You can remove
                # thinking blocks from the start, end, or all of the history"
                # (platform.claude.com/docs/en/build-with-claude/preserved-thinking). Reported on
                # `context_edits` so the role records it.
                _strip_thinking(provider_messages, dropped_from)
                response, prompt_tokens = await send()
        if schema is not None:
            try:
                parsed = _parsed(response, schema)
            except Exception as exc:
                # A whole answer that does not parse: billed what it used, as a failed attempt.
                bill_partial(exc, _anthropic_usage(getattr(response, "usage", None)))
                raise
        else:
            parsed = None

        # ONE extraction pass over the turn the model authored, whichever method sent it.
        text_parts = []
        tool_calls: list[ToolCall] = []
        provider_parts: list[dict[str, Any]] = []
        for block in response.content:
            btype = getattr(block, "type", None)
            # EVERY block is carried, in emission order — this list is the turn, and
            # `_assistant_blocks` replays it verbatim. The typed extractions below are views
            # onto it for the harness, not a second source of truth.
            provider_parts.append(_block_to_dict(block))
            if btype == "text":
                text_parts.append(block.text)
            elif btype == "tool_use":
                tool_calls.append(
                    ToolCall(id=block.id, name=block.name, arguments=dict(block.input or {}))
                )

        stop = stop_from_anthropic(response)
        if (stop == "truncated" and response.content
                and getattr(response.content[-1], "type", None) == "tool_use"):
            # The output limit cut the last block mid-call: what arrived of its input (the SDK's
            # partial parse, `{}` at worst) is never run (row CAP; F-1, ledger ar-b6f9d331).
            tool_calls[-1] = tool_calls[-1].model_copy(
                update={"arguments_error": CUT_OFF_ARGUMENTS})
        elif stop == "refusal":
            # "a refusal can cut a tool_use off mid-input, so never execute that turn's tools"
            # (claude-api skill, shared/tool-use-concepts.md; review R1): no call of it runs.
            tool_calls = [call.model_copy(update={"arguments_error": REFUSED_TURN_ARGUMENTS})
                          for call in tool_calls]

        usage = getattr(response, "usage", None)
        return ModelResponse(
            content="".join(text_parts),
            parsed=parsed,
            tool_calls=tool_calls,
            usage=_anthropic_usage(usage),
            prompt_tokens=prompt_tokens,
            stop=stop,
            has_unresolved_server_tool=_has_unresolved_server_tool(provider_parts),
            context_edits=_context_edits(response) + (
                [{"type": "thinking_dropped", "from_message": dropped_from}]
                if dropped_from is not None else []
            ),
            provider_parts=provider_parts,
            raw=response,
        )


async def _stream(messages_api: Any, request: dict[str, Any], seen: dict[str, Any]) -> Any:
    """Send ``request`` as a stream and return the message the SDK accumulated from its events.

    The SDK's own helper (``messages.stream``) builds the final ``Message``, "identical to what
    `client.messages.create()` returns" (platform.claude.com/docs/en/build-with-claude/streaming).
    What is ours:

    - a stream that ends without ``message_stop`` is a dropped connection, never a short answer
      ("If the server closes the connection in mid-stream, the stream ends with no error. Check
      that a `message_stop` event arrived", .../api/errors, SDK error types);
    - an ``error`` event is raised as :class:`StreamErrorEvent` with its type's documented status
      (``_ERROR_STATUS``), so the retry policy reads it as the same error before the stream;
    - ``usage.iterations`` (per-pass usage of a server-side tool loop), when ``message_delta``
      carries it, is kept on the final usage: the non-beta accumulator copies only the usage
      fields it types;
    - ``seen["usage"]`` holds the usage the stream has reported so far (the accumulator's own,
      updated in place by each ``message_delta``), so a failed attempt is billed what it used;
    - ``seen["prompt_tokens"]`` is the request's size, ``message_start``'s usage (input + cache
      read + cache write), read before any ``message_delta`` updates it in place: the final usage
      sums every pass of a server-side tool loop and stays for billing only (measured, Sonnet 5 with
      tool search, 2026-12-02: ``message_start`` 7,164 = ``count_tokens`` exactly, final 14,752;
      ``logs/dev/c2-probe-20261202/``). "The token counts shown in the `usage` field of the
      `message_delta` event are *cumulative*" (.../build-with-claude/streaming, "Event types";
      its web search sample: 2,679 input at ``message_start``, 10,682 at ``message_delta``).
    """
    from anthropic import APIStatusError

    message: Any = None
    iterations: Any = None
    try:
        async with messages_api.stream(**request) as stream:
            async for event in stream:
                etype = getattr(event, "type", None)
                if etype == "message_start":
                    seen["usage"] = usage = stream.current_message_snapshot.usage
                    seen["prompt_tokens"] = sum(int(_field(usage, key) or 0) for key in (
                        "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                elif etype == "message_delta":
                    found = _field(getattr(event, "usage", None), "iterations")
                    if found is not None:
                        iterations = found
                elif etype == "message_stop":
                    # The last event: the accumulated message is whole. Reading stops here.
                    message = stream.current_message_snapshot
                    break
    except APIStatusError as exc:
        if exc.status_code != 200:  # an HTTP error before the stream: the SDK's own class
            raise
        etype = getattr(exc, "type", None)
        raise StreamErrorEvent(
            str(exc), status_code=_ERROR_STATUS.get(etype or ""), type=etype,
        ) from exc
    if message is None:
        raise StreamInterrupted("the Anthropic stream closed before `message_stop`")
    usage = getattr(message, "usage", None)
    if iterations is not None and usage is not None and _field(usage, "iterations") is None:
        setattr(usage, "iterations", iterations)
    return message


def tool_entry(tool: Mapping[str, Any]) -> dict[str, Any]:
    """The Messages API entry for one of our tool definitions, as :meth:`AnthropicProvider.call`
    sends it (before its tool-search and cache marks): name, description, input schema and, for a
    tool that asks for it, ``strict``.

    Strict mode is OPT-IN per tool and off by default: without it Anthropic documents that Claude
    "might return incompatible types or omit required fields", which is exactly what a live lead did
    to a required chain (2026-09-02). A tool that asks for enforcement gets it; the schema must then
    sit inside the compilable subset (`additionalProperties: false` on every object, every property
    in `required`), which `react._strictify` guarantees, and inside the documented complexity limits
    (`models.schema_limits`)."""
    entry: dict[str, Any] = {
        "name": tool["name"],
        "description": tool.get("description", ""),
        "input_schema": tool.get("input_schema", {"type": "object", "properties": {}}),
    }
    if tool.get("strict"):
        entry["strict"] = True
    return entry


def output_format(schema: type[BaseModel]) -> dict[str, Any]:
    """The ``output_config.format`` :meth:`AnthropicProvider.call` sends for ``schema``: the SDK's
    own transform (``anthropic.lib._parse._transform.to_json_output_format``, what
    ``messages.stream(output_format=schema)`` would send)."""
    from anthropic.lib._parse._transform import to_json_output_format

    return dict(to_json_output_format(schema))


def _parsed(message: Any, schema: type[BaseModel]) -> dict[str, Any] | None:
    """The structured answer, parsed as the SDK's own parse does (``parse_text`` over every text
    block, the first that yields a value): a text block that is not the schema raises."""
    from pydantic import TypeAdapter

    adapter = TypeAdapter(schema)
    found: Any = None
    for block in getattr(message, "content", None) or ():
        if getattr(block, "type", None) == "text":
            value = adapter.validate_json(block.text)
            if found is None and value:
                found = value
    return found.model_dump(mode="json") if found is not None else None


def output_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """The JSON output schema :meth:`AnthropicProvider.call` sends for ``schema``: the SDK's
    ``output_format(schema)`` sends ``to_json_output_format(schema)``'s schema (the SDK's own
    transform of the Pydantic schema; ``anthropic.lib._parse._transform``)."""
    return dict(output_format(schema)["schema"])


def request_schemas(tools: Sequence[Mapping[str, Any]] | None,
                    schema: type[BaseModel] | None) -> tuple[list[dict], list[dict]]:
    """The schemas one request compiles into grammars, as this adapter sends them: the input schema
    of each strict tool entry (:func:`tool_entry`) and the JSON output schema (:func:`output_schema`).
    What Anthropic's schema complexity limits count (``models.schema_limits``)."""
    strict = [entry["input_schema"] for entry in map(tool_entry, tools or ()) if entry.get("strict")]
    return strict, ([output_schema(schema)] if schema is not None else [])


def _thinking_binding_refusal(exc: BaseException) -> int | None:
    """The message index a preserved-thinking refusal names, or ``None`` for any other error.

    The documented 400: *"messages.1.content.0: Invalid `signature` in `thinking` block. The block
    is bound to a different conversation."* (.../build-with-claude/preserved-thinking).
    """
    import re

    text = str(getattr(exc, "message", "") or exc)
    if "bound to a different conversation" not in text:
        return None
    found = re.search(r"messages\.(\d+)", text)
    return int(found.group(1)) if found else 0


def _strip_thinking(provider_messages: list[dict], start: int) -> None:
    """Remove ``thinking`` / ``redacted_thinking`` blocks from ``provider_messages[start:]``."""
    for message in provider_messages[start:]:
        content = message.get("content")
        if message.get("role") == "assistant" and isinstance(content, list):
            message["content"] = [
                b for b in content
                if not (isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"))
            ]


def _tool_choice_block(tool_choice: str) -> dict[str, str]:
    """Neutral ``tool_choice`` → the Messages-API block.

    ``"none"`` keeps the declarations in the request while forbidding a call; Anthropic
    prices it alongside ``auto`` in the tool-use system-prompt table
    (platform.claude.com/docs/en/agents-and-tools/tool-use/overview), i.e. the tools are
    still sent. A terminal compose wants exactly that: the trajectory's ``tool_use`` blocks
    resolve, and the model must answer rather than call again.
    """
    if tool_choice == "required":
        return {"type": "any"}
    return {"type": "none"} if tool_choice == "none" else {"type": "auto"}


def _anthropic_usage(usage: Any) -> ModelUsage:
    """Map an Anthropic ``usage`` object into the neutral non-overlapping buckets ([I5]).

    Anthropic's ``input_tokens`` is already the *uncached* remainder; cached volume is reported
    separately as ``cache_read_input_tokens`` and ``cache_creation_input_tokens``, so no subtraction
    is needed. Thinking is billed as output and already counted in ``output_tokens``, so
    ``reasoning_tokens`` stays 0. The object itself rides as ``vendor``, what litellm prices.
    """
    if usage is None:
        return ModelUsage()
    vendor = _usage_json(usage)
    if _compaction_iterations(usage):
        # A call that compacted: "To calculate total tokens consumed and billed for a request, sum
        # across all entries in the `usage.iterations` array" — all four classes, so a top level
        # that may or may not include the compaction step's cache traffic is never added twice.
        totals = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 0}
        for step in _field(usage, "iterations") or ():
            for key in totals:
                totals[key] += int(_field(step, key) or 0)
        return ModelUsage(
            input_tokens=totals["input_tokens"],
            output_tokens=totals["output_tokens"],
            cache_read_tokens=totals["cache_read_input_tokens"],
            cache_write_tokens=totals["cache_creation_input_tokens"],
            vendor=vendor,
        )
    return ModelUsage(
        input_tokens=_field(usage, "input_tokens") or 0,
        output_tokens=_field(usage, "output_tokens") or 0,
        cache_read_tokens=_field(usage, "cache_read_input_tokens") or 0,
        cache_write_tokens=_field(usage, "cache_creation_input_tokens") or 0,
        vendor=vendor,
    )


def _usage_json(usage: Any) -> dict[str, Any]:
    """The usage object as JSON, as the vendor sent it (``iterations`` included when the stream
    kept it): what litellm prices (``observability.costs``)."""
    return usage_json(usage)


def _field(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _compaction_iterations(usage: Any) -> list[Any]:
    """The ``compaction`` entries of ``usage.iterations`` (B6).

    "The top-level `input_tokens` and `output_tokens` do not include compaction iteration usage
    … To calculate total tokens consumed and billed for a request, sum across all entries in the
    `usage.iterations` array" (.../compaction-threshold, "Understanding usage"). Their presence
    marks a call that compacted; ``_anthropic_usage`` then bills the sum over every entry of
    ``usage.iterations`` in place of the top level.
    """
    return [
        step for step in (_field(usage, "iterations") or ())
        if _field(step, "type") == "compaction"
    ]


def _context_edits(response: Any) -> list[dict[str, Any]]:
    """Extract the provider-native context-management edits applied to ``response``.

    Anthropic reports cleared context under ``response.context_management.applied_edits``
    (present only on the beta context-management path; each edit e.g.
    ``{"type": "clear_tool_uses_20250919", "cleared_tool_uses": N, "cleared_input_tokens": M}``).
    Returns ``[]`` when the field is absent (every non-beta call). Live-verified 2026-07-28.
    """
    cm = getattr(response, "context_management", None)
    applied = getattr(cm, "applied_edits", None) if cm is not None else None
    edits: list[dict[str, Any]] = []
    # B6: a compaction this call ran is reported here too, with its own token cost.
    usage = getattr(response, "usage", None)
    summaries = [
        _field(b, "content") for b in getattr(response, "content", ()) or ()
        if _field(b, "type") == "compaction"
    ]
    for n, step in enumerate(_compaction_iterations(usage) if usage is not None else ()):
        summary = summaries[n] if n < len(summaries) else None
        edits.append({
            "type": "compaction",
            "input_tokens": int(_field(step, "input_tokens") or 0)
            + int(_field(step, "cache_read_input_tokens") or 0),
            "output_tokens": int(_field(step, "output_tokens") or 0),
            "summary_chars": len(summary) if isinstance(summary, str) else None,
        })
    if not applied:
        return edits
    for edit in applied:
        try:
            edits.append(edit.model_dump(mode="json"))
        except Exception:  # noqa: BLE001 — a report we cannot serialize must never break the call
            edits.append({"type": getattr(edit, "type", "unknown")})
    return edits


def _figure_blocks(figure: FigureRef, plan: MediaPlan | None = None) -> list[dict[str, Any]]:
    """Render one figure as Anthropic content blocks: a caption then the image bytes.

    Loading bytes here is the multimodal boundary — the only place a figure's pixels
    enter a request (elsewhere figures travel as lightweight ``FigureRef``). The caption is
    rendered verbatim: the presentation layer may prefix it with the report-local number
    ("Figure 1 — …") or the catalog handle ("[analyst_worker_0:2] …"), so prose references
    line up with the images (V-4).
    """
    caption = f"{figure.caption} (produced by {figure.produced_by})"
    resolved = (plan or MediaPlan()).resolve(figure)
    text = {"type": "text", "text": caption_with_note(caption, resolved)}
    if resolved.dropped:
        # The caption and the reason survive even when the pixels cannot: a model told what it is
        # missing reasons honestly about it, where a silently absent figure invites invention.
        return [text]
    return [
        text,
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": resolved.mime,
                "data": resolved.b64(),
            },
        },
    ]


def _document_blocks(document: Any, plan: MediaPlan | None) -> list[dict[str, Any]]:
    """One document as blocks: a note when the guard altered or withheld it, then the document."""
    resolved = plan.resolve(document) if plan is not None else MediaPlan().resolve(document)
    if resolved.dropped:
        return [{"type": "text", "text": resolved.note or ""}]
    blocks: list[dict[str, Any]] = []
    if resolved.note:
        blocks.append({"type": "text", "text": resolved.note})
    blocks.append({
        "type": "document",
        "source": {"type": "base64", "media_type": resolved.mime, "data": resolved.b64()},
    })
    return blocks


def _tool_result_block(part: ToolResultPart, plan: MediaPlan | None) -> dict:
    """One ``tool_result`` block, with that part's figures NESTED inside its ``content``.

    ``content`` takes either a string or a list of nested blocks: *"a list of nested content
    blocks ... These content blocks can use the `text`, `image`, `document`, or `search_result`
    types"*, with a worked *"Example of tool result with images"* that is exactly a `text` block
    followed by an `image` block
    (platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls). A caption and its
    pixels belong there rather than in a message of their own.

    **Three documented rules bind here, and only nesting satisfies all three.** The first two
    constrain the MESSAGE top level — what may sit as a *sibling* of a ``tool_result`` block — and
    the third is about composing image content. Nesting moves the caption from sibling position to
    inside the result, so it answers all three at once instead of trading one against another.

    1. *"Adding text blocks immediately after `tool_result`"* teaches Claude to end its turn and
       produces an *"empty response (exactly 2-3 tokens with no content) with
       `stop_reason: "end_turn"` ... particularly after tool results"*
       (.../build-with-claude/handling-stop-reasons). Legal, but it killed a run's slot 3.
    2. When the same assistant turn also called a server tool whose result has not arrived,
       *"that message must contain nothing except the `tool_result` blocks"*, and *"Adding
       anything after the `tool_result` blocks in that user message, such as text, ends the
       assistant turn; for a server tool Claude called directly, the request then fails with a
       400"* (same page). Not legal.
    3. For several images, *"introduce each one with a short text label (`Image 1:`, `Image 2:`,
       and so on) so you can refer to them by name"* (.../build-with-claude/vision).

    F5f (2026-09-09) answered rule 1 by moving the figures into a following user message, which is
    still "anything after the tool_result blocks" and so broke rule 2. Measured: a worker called
    tool search and ``review_report`` in one turn, the result carried 4 figures, and the run died
    on ``tool_search_tool_bm25 tool use with id srvtoolu_01PCDhG72zkmP2EY5L4D1nmX was found
    without a corresponding tool_search_tool_bm25_tool_result block`` after 3h34m and $42.11 with
    4 tools already committed.

    **Volume is unchanged by this.** Nesting is limit-neutral: *"All `image` blocks in the request
    count toward this threshold, including images from earlier conversation turns that you resend
    and images nested inside `tool_result` content"*. Captions are text blocks, and no limit counts
    those, so interleaving one per image (rule 3) is free.

    It also fixes a shape no model ever asked for: a figure the media guard **withholds** used to
    degrade to a bare caption block immediately after the results, i.e. rule 1's forbidden
    arrangement reached by our own guard rather than by a tool.
    """
    block: dict = {
        "type": "tool_result",
        "tool_use_id": part.tool_call_id,
        "is_error": part.is_error,
    }
    figure_blocks: list[dict] = []
    for figure in part.figures:
        figure_blocks.extend(_figure_blocks(figure, plan))
    # A document the tool opened nests here too (R2): "a list of nested content blocks ... can use
    # the `text`, `image`, `document`, or `search_result` types", with a worked "Example of tool
    # result with documents" (same page).
    for document in part.documents:
        figure_blocks.extend(_document_blocks(document, plan))
    if not figure_blocks:
        # No figures: the bare string this adapter has always sent, byte-identical, so the common
        # path's cached prefix is untouched.
        block["content"] = part.content
        return block
    nested: list[dict] = []
    if part.content:
        nested.append({"type": "text", "text": part.content})
    nested.extend(figure_blocks)
    block["content"] = nested
    return block


def _assistant_blocks(turn: ModelResponse) -> list[dict]:
    """Rebuild one assistant turn's content blocks.

    The documented rule for a tool-use continuation is to **echo the assistant message exactly as
    received**: *"when you return a tool result, the thinking blocks from the assistant message
    must come back with it"*, and *"rebuilding the message or filtering out `redacted_thinking`
    blocks triggers a 400 error"*
    (platform.claude.com/docs/en/build-with-claude/thinking-tool-workflows). Its sample code is
    literally ``{"role": "assistant", "content": response.content}``. So when we hold the array
    Anthropic authored — the normal path — it goes back whole, unfiltered and unreordered.

    Only a turn **we synthesized** (a test fake, anything built as
    ``ModelResponse(tool_calls=[…])``) has no array to echo; it is rebuilt from the interpreted
    views. A request declaring no tools used to take that path too, because a block naming a tool
    is rejected when that tool is absent (*"Tool reference 'x' not found in available tools"*,
    run-killer 2026-07-29) and filtering the offending blocks out is what the rule above forbids.
    That dilemma is now resolved upstream rather than here: a terminal compose declares its tools
    with ``tool_choice={"type": "none"}``, so every reference resolves and the echo path always
    applies.
    """
    if turn.provider_parts:
        return list(turn.provider_parts)
    blocks: list[dict] = []
    if turn.content:
        blocks.append({"type": "text", "text": turn.content})
    for call in turn.tool_calls:
        blocks.append(
            {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
        )
    return blocks


def _to_anthropic_messages(
    messages: Sequence[ConversationMessage],
    plan: MediaPlan | None = None,
) -> tuple[str | None, list[dict]]:
    """Split system text out and translate the rest into Anthropic message dicts.

    ``ModelResponse`` → an assistant message from that turn's blocks (:func:`_assistant_blocks`);
    ``ToolResultMessage`` → a user message with ``tool_result`` blocks; plain
    ``ModelMessage`` → a text message (system text is joined and returned).
    """
    system_texts: list[str] = []
    provider_messages: list[dict] = []
    for message in messages:
        if isinstance(message, ModelResponse):
            blocks = _assistant_blocks(message)
            provider_messages.append({"role": "assistant", "content": blocks})
        elif isinstance(message, ToolResultMessage):
            # ONE user message holding nothing but tool_result blocks, each carrying its own
            # figures nested inside its content (:func:`_tool_result_block`). Anything beside
            # those blocks — a text block here, or a whole following message — ends the assistant
            # turn, and 400s when the turn also has an unresolved server-tool call.
            content: list[dict] = [_tool_result_block(part, plan) for part in message.results]
            provider_messages.append({"role": "user", "content": content})
        elif message.role == "system":
            system_texts.append(message.content)
        elif message.figures or message.documents:
            # A user message carrying figures: its text, then each caption and image (B6), then
            # its documents (R2).
            blocks: list[dict] = [{"type": "text", "text": message.content}]
            for figure in message.figures:
                blocks.extend(_figure_blocks(figure, plan))
            for document in message.documents:
                blocks.extend(_document_blocks(document, plan))
            provider_messages.append({"role": message.role, "content": blocks})
        else:
            provider_messages.append({"role": message.role, "content": message.content})
    return ("\n".join(system_texts) or None), provider_messages


def _system_param(system: str | None, cache_prefix: bool) -> Any:
    """Return the ``system`` request value, marking it cacheable when requested."""
    if system is None:
        return None
    if cache_prefix:
        return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    return system


def _mark_last_block_cacheable(provider_messages: list[dict]) -> None:
    """Mark the current Anthropic conversation tail as a prompt-cache breakpoint.

    When the tail is a tool-result turn the breakpoint now lands on a ``tool_result`` block, where
    it used to land on an ``image`` block of the following figure message (:func:
    `_tool_result_block`). ``cache_control`` is a field of ``ToolResultBlockParam`` in
    anthropic 0.104.1, so this is type-legal — but it is **SDK evidence only**: Anthropic's prose
    documents ``cache_control`` on a tool_result nowhere, so do not upgrade this note to a citation.
    """
    if not provider_messages:
        return
    content = provider_messages[-1].get("content")
    cache_control = {"type": "ephemeral"}
    if isinstance(content, str):
        provider_messages[-1]["content"] = [
            {"type": "text", "text": content, "cache_control": cache_control}
        ]
    elif isinstance(content, list) and content and isinstance(content[-1], dict):
        content[-1]["cache_control"] = cache_control

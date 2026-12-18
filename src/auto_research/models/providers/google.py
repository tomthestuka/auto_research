"""Google Gemini provider adapter."""

import copy
import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel

from auto_research.models.providers._json import loads_first_json_object, usage_json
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
    CUT_OFF_ARGUMENTS,
    REFUSED_TURN_ARGUMENTS,
    stop_from_google,
)
from auto_research.schemas import DocumentRef, FigureRef

_log = logging.getLogger(__name__)

# String `format` values Gemini's response schema accepts (others are stripped).
_GEMINI_SUPPORTED_FORMATS = {"date-time", "enum"}


def _to_gemini_schema(model: type[BaseModel]) -> dict:
    """Convert a Pydantic model to a Gemini-compatible response schema (dict).

    Gemini's structured-output schema dialect is a restricted OpenAPI subset: it
    rejects `additionalProperties`, `$ref`/`$defs` (refs must be inlined),
    `default`/`title`, and most string `format` values. We inline refs and strip
    the unsupported keywords from a copy of the Pydantic schema.
    """
    raw = model.model_json_schema()
    defs = raw.get("$defs", {})
    resolved = _inline_refs(raw, defs)
    if isinstance(resolved, dict):
        resolved.pop("$defs", None)
    _clean_gemini(resolved)
    return resolved


def _gemini_usage(usage: Any) -> ModelUsage:
    """Map a Gemini ``usage_metadata`` object into the neutral non-overlapping buckets ([I5]).

    ``prompt_token_count`` is the TOTAL prompt tokens (cached + uncached); ``cached_content_token_count``
    is the cached subset (billed at a reduced rate), so uncached full-price input = total - cached.
    ``candidates_token_count`` excludes thinking, which Gemini reports separately as
    ``thoughts_token_count`` and bills as output — so output = candidates + thoughts, with thoughts
    surfaced as ``reasoning_tokens``. Implicit caching has no write premium, so ``cache_write_tokens``
    stays 0. The object itself (as Gemini's JSON, ``usageMetadata``) rides as ``vendor``, what litellm
    prices.
    """
    if usage is None:
        return ModelUsage()
    vendor = usage_json(usage, by_alias=True)
    total_input = getattr(usage, "prompt_token_count", 0) or 0
    cached = getattr(usage, "cached_content_token_count", 0) or 0
    candidates = getattr(usage, "candidates_token_count", 0) or 0
    thoughts = getattr(usage, "thoughts_token_count", 0) or 0
    return ModelUsage(
        input_tokens=max(total_input - cached, 0),
        output_tokens=candidates + thoughts,
        cache_read_tokens=cached,
        reasoning_tokens=thoughts,
        vendor=vendor,
    )


def _inline_refs(node: Any, defs: dict) -> Any:
    """Return a deep copy of ``node`` with every ``$ref`` to ``$defs`` inlined."""
    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            name = ref.split("/")[-1]
            target = defs.get(name, {})
            merged = _inline_refs(copy.deepcopy(target), defs)
            # Preserve any sibling keys (e.g. description) alongside the inlined ref.
            if isinstance(merged, dict):
                for key, value in node.items():
                    if key != "$ref":
                        merged[key] = _inline_refs(value, defs)
            return merged
        return {key: _inline_refs(value, defs) for key, value in node.items()}
    if isinstance(node, list):
        return [_inline_refs(item, defs) for item in node]
    return node


def _clean_gemini(node: Any) -> None:
    """Strip Gemini-unsupported schema keywords in place.

    ``properties`` is handled specially: its keys are field *names* (which may
    legitimately be ``title``/``default``/``format``), not schema keywords, so we
    recurse into the field subschemas without stripping the field names.
    """
    if isinstance(node, dict):
        node.pop("additionalProperties", None)
        node.pop("default", None)
        node.pop("title", None)
        fmt = node.get("format")
        if isinstance(fmt, str) and fmt not in _GEMINI_SUPPORTED_FORMATS:
            node.pop("format")
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                for subschema in value.values():
                    _clean_gemini(subschema)
            else:
                _clean_gemini(value)
    elif isinstance(node, list):
        for item in node:
            _clean_gemini(item)


def _response_parts(response: Any) -> list:
    """The first candidate's content parts, or ``[]`` (a blocked/empty candidate has none)."""
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return []
    content = getattr(candidates[0], "content", None)
    return list(getattr(content, "parts", None) or [])


def _part_to_dict(part: Any) -> dict[str, Any]:
    """Plain-dict view of a Gemini ``Part``, dropping unset fields (for verbatim replay)."""
    try:
        return part.model_dump(mode="json", exclude_none=True)
    except Exception:  # noqa: BLE001 — a part we cannot serialize must never break the call
        return {}


def _has_unresolved_server_tool(parts: list) -> bool:
    """Does this turn hold a server-executed call with no result part? (A1)

    Gemini's hosted tools (Google Search, Maps, URL context, File Search, code execution, agentic
    video's media processing) run on Google's servers, and the vendor documents the whole round
    trip as landing in one response:
    *"For built-in tools … the entire process happens within one API call"* and *"In a single
    response, the API returns the `toolCall` and `toolResponse` parts for the built-in tool call.
    For the function (custom tool) call, the API returns the `functionCall` call part, to which
    the user provides the `functionResponse` part in the next turn"*
    (ai.google.dev/gemini-api/docs/tools, .../generate-content/tool-combination). Corroborating:
    `FinishReason` carries no pause value, so there is no Gemini analogue of the state a
    suspendable hosted-tool loop would have to report.

    **So why a predicate rather than `False`?** Because the vendor contradicts itself. The SDK's
    `Part.tool_response` field says *"populated by the client with the results of executing the
    corresponding ToolCall"* — which would make an unpaired `tool_call` a legitimate state —
    while `ToolResponse`'s own docstring says *"The client is NOT expected to execute this
    ToolCall"* and the public doc says both arrive together. No page resolves it, and a constant
    would be betting on one of two contradicting vendor statements.

    It cannot fire today regardless, and that is locked twice over: the adapter builds `tools`
    only from `types.Tool(function_declarations=...)`, and never sets
    `ToolConfig.include_server_side_tool_invocations`, which is what makes these parts visible at
    all. The census tests in `test_providers.py` are what would catch that changing.

    Two arms, because the two pairs identify themselves differently:

    * **Hosted tools pair by id** (`ToolCall.id` — *"The server returns the tool response with the
      matching `id`"*), and parallel hosted calls are supported, so counting would be wrong.
    * **Code execution falls back to counting**, because `ExecutableCode.id` is optional and
      documented as *"not supported in Vertex AI"* — an id-set difference over two `None`s would
      silently read as resolved.

    Reads the live parts rather than the captured dicts: the parts are the provider's own objects,
    and `provider_parts` is a serialized view whose length this function must not depend on.
    Scoped to `candidates[0]`, matching `_response_parts` and `stop_from_google`.
    """
    hosted_calls: set = set()
    hosted_results: set = set()
    code_calls = 0
    code_results = 0
    for part in parts:
        call = getattr(part, "tool_call", None)
        if call is not None:
            hosted_calls.add(getattr(call, "id", None))
        result = getattr(part, "tool_response", None)
        if result is not None:
            hosted_results.add(getattr(result, "id", None))
        if getattr(part, "executable_code", None) is not None:
            code_calls += 1
        if getattr(part, "code_execution_result", None) is not None:
            code_results += 1
    # An id-less hosted call never matches, so it reads unresolved — fail closed.
    return bool(hosted_calls - hosted_results) or code_calls > code_results


def _part_from_dict(data: Mapping[str, Any], types: Any) -> Any | None:
    """Rebuild a carried ``Part`` from its dict form; ``None`` when it cannot be rebuilt.

    Unlike the other two providers, Gemini's message content is typed SDK objects rather than
    dicts, so a carried part has to be revalidated rather than spliced in as-is. The dict came
    from that same SDK's ``model_dump``, so a failure here means the round trip is lossy — it is
    logged rather than swallowed, because a silently dropped part is the failure mode this whole
    carrier exists to remove.
    """
    if not data:
        return None
    try:
        return types.Part.model_validate(dict(data))
    except Exception as exc:  # noqa: BLE001 — losing one part must not fail the call
        _log.warning("dropping a carried Gemini part that would not rebuild (%s): %s", exc, data)
        return None


def _document_parts(document: Any, types: Any, plan: MediaPlan | None) -> list:
    """One document as parts: a note when the guard altered or withheld it, then the bytes."""
    resolved = plan.resolve(document) if plan is not None else MediaPlan().resolve(document)
    if resolved.dropped:
        return [types.Part.from_text(text=resolved.note or "")]
    parts: list = []
    if resolved.note:
        parts.append(types.Part.from_text(text=resolved.note))
    parts.append(types.Part.from_bytes(data=resolved.data, mime_type=resolved.mime))
    return parts


def _figure_parts(figure: FigureRef, types: Any, plan: MediaPlan | None = None) -> list:
    """Render one figure as Gemini ``Part``s: a caption then the image bytes.

    Loading bytes here is the multimodal boundary — the only place a figure's pixels
    enter a request (elsewhere figures travel as lightweight ``FigureRef``). The caption is
    rendered verbatim: the presentation layer may prefix it with the report-local number
    ("Figure 1 — …") or the catalog handle ("[analyst_worker_0:2] …") so prose lines up
    with the images (V-4).
    """
    caption = f"{figure.caption} (produced by {figure.produced_by})"
    resolved = (plan or MediaPlan()).resolve(figure)
    text = types.Part.from_text(text=caption_with_note(caption, resolved))
    if resolved.dropped:
        return [text]
    return [
        text,
        types.Part.from_bytes(data=resolved.data, mime_type=resolved.mime),
    ]


def _to_gemini_contents(
    messages: Sequence[ConversationMessage], types: Any, plan: MediaPlan | None = None
) -> tuple[str | None, list]:
    """Split system text out and translate the rest into Gemini ``Content`` turns.

    ``ModelResponse`` → a ``model`` turn rebuilt from that turn's parts;
    ``ToolResultMessage`` → a ``user`` turn with ``function_response`` parts
    (keyed by tool name); plain ``ModelMessage`` → a text turn.

    A turn Gemini authored is echoed VERBATIM, for the reason its docs give: we manage
    conversation state ourselves (stateless mode), where *"you MUST always resend all `thought`
    blocks exactly as they were received from the model"* and *"should NOT remove or modify thought
    blocks from the history, as they contain the signatures required for the model to continue its
    reasoning"* (ai.google.dev/gemini-api/docs/thinking#signatures). Signatures sit on ``thought``
    steps and on built-in tool steps, and a ``Part`` is a struct rather than a tagged union, so a
    call's ``thought_signature`` rides on the same part as its ``function_call`` — echoing the
    array keeps them together. Dropping it is why Gemini's multi-turn tool use breaks today
    (``Function call is missing a thought_signature``, [I8]).

    A turn we synthesized has no array to echo, so it is rebuilt from the interpreted views, with
    the signature taken off the call's ``provider_fields``.
    """
    system_texts: list[str] = []
    contents: list = []
    for message in messages:
        if isinstance(message, ModelResponse):
            if message.provider_parts:
                parts = [_part_from_dict(part, types) for part in message.provider_parts]
                parts = [part for part in parts if part is not None]
            else:
                parts = []
                if message.content:
                    parts.append(types.Part.from_text(text=message.content))
                for call in message.tool_calls:
                    signature = call.provider_fields.get("thought_signature")
                    parts.append(
                        types.Part(
                            function_call=types.FunctionCall(name=call.name, args=call.arguments),
                            **({"thought_signature": signature} if signature else {}),
                        )
                    )
            contents.append(types.Content(role="model", parts=parts))
        elif isinstance(message, ToolResultMessage):
            parts = [
                types.Part.from_function_response(name=part.name, response={"result": part.content})
                for part in message.results
            ]
            contents.append(types.Content(role="user", parts=parts))
            # A tool's figures live inline at this turn: a user Content carrying the image(s)
            # placed right after the function_response Content, so they replay in place every
            # round and land in the (implicit) cached prefix as the loop grows.
            figure_parts: list = []
            for part in message.results:
                for figure in part.figures:
                    figure_parts.extend(_figure_parts(figure, types, plan))
                for document in part.documents:  # a document the tool opened (R2)
                    figure_parts.extend(_document_parts(document, types, plan))
            if figure_parts:
                contents.append(types.Content(role="user", parts=figure_parts))
        elif message.role == "system":
            system_texts.append(message.content)
        else:
            role = "model" if message.role == "assistant" else "user"
            parts = [types.Part.from_text(text=message.content)]
            for figure in message.figures:  # a user message carrying figures (B6)
                parts.extend(_figure_parts(figure, types, plan))
            for document in message.documents:  # and documents (R2)
                parts.extend(_document_parts(document, types, plan))
            contents.append(types.Content(role=role, parts=parts))
    return ("\n".join(system_texts) or None), contents


# Gemini's documented media limits (ai.google.dev/gemini-api/docs/image-understanding and
# .../files). Enforced per request by `_media.plan_for_call`. The binding one is the **20 MB total
# inline** ceiling — by far the tightest of the three providers, and the reason a figure-heavy
# ReAct loop needs the whole-request budget rather than per-item checks alone.
_LIMITS = MediaLimits(
    # "PNG, JPEG, WEBP, HEIC, HEIF".
    image_mimes=frozenset(
        {"image/png", "image/jpeg", "image/webp", "image/heic", "image/heif"}
    ),
    doc_mimes=frozenset({"application/pdf", "text/plain"}),
    # "Gemini models support a maximum of 3,600 image files per request".
    max_images=3600,
    # "Inline image data is capped at a total request size of 20MB (text prompts, system
    # instructions, and inline bytes combined)." Files API would lift this — deferred (§12).
    max_request_bytes=20 * 1024 * 1024,
)


class GoogleProvider:
    """Thin adapter around Google Gen AI models.

    Native structured output uses ``response_mime_type="application/json"`` plus a
    ``response_schema`` (the Pydantic model); function calling passes ``FunctionDeclaration``s.
    Both may be declared in one request (live-verified 2026-08-04 on ``gemini-3.5-flash``,
    which lifts the old "function calling with a json response mime type is unsupported"
    restriction). Responses are read part-by-part rather than through the ``.text`` /
    ``.function_calls`` accessors, which flatten a mixed turn; parts we do not interpret ride
    on ``ModelResponse.provider_parts``. Prior ``ModelResponse`` / ``ToolResultMessage`` turns
    are replayed as ``function_call`` / ``function_response`` parts (Google correlates results
    to calls by tool name). Implicit context caching is on by default for current Gemini, so
    ``cache_prefix`` is accepted as a no-op.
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
        """Call Google and normalize the response."""

        from google import genai
        from google.genai import types

        # One media plan for the WHOLE request (§stateless: this is the only point that sees
        # every image in the conversation plus this call's attachments at once).
        plan = plan_for_call(
            messages, images, documents, _LIMITS,
            reserved_bytes=nonmedia_weight(messages, tools=tools),
        )
        system, contents = _to_gemini_contents(messages, types, plan)
        extra_parts: list[Any] = []
        for document in documents:
            resolved = plan.resolve(document)
            if resolved.dropped:
                # Withheld, never silent — the model is told which document it lost and why.
                extra_parts.append(types.Part.from_text(text=resolved.note or ""))
                continue
            if resolved.note:  # sent, but changed since its receipt (F26): say so
                extra_parts.append(types.Part.from_text(text=resolved.note))
            extra_parts.append(
                types.Part.from_bytes(data=resolved.data, mime_type=resolved.mime)
            )
        # Cross-agent figures (from another agent's report) ride this call-time channel;
        # figures a tool produced *this* loop live inline at their tool-result turn instead
        # (see `_to_gemini_contents`).
        for figure in images:
            extra_parts.extend(_figure_parts(figure, types, plan))
        if extra_parts:
            contents.append(types.Content(role="user", parts=extra_parts))

        params = dict(config.parameters)
        if system is not None:
            params["system_instruction"] = system
        if "thinking_config" in params:
            params["thinking_config"] = types.ThinkingConfig(**params["thinking_config"])

        if schema is not None:
            params["response_mime_type"] = "application/json"
            params["response_schema"] = _to_gemini_schema(schema)
        if tools is not None:
            params["tools"] = [
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=tool["name"],
                            description=tool.get("description", ""),
                            parameters=tool.get("input_schema", {"type": "object", "properties": {}}),
                        )
                        for tool in tools
                    ]
                )
            ]
            # ``NONE`` keeps the declarations while forbidding a call — *"Model is prohibited
            # from making function calls"* (ai.google.dev/gemini-api/docs/function-calling) —
            # which is what a terminal compose declares so its replayed parts still resolve.
            mode = {"required": "ANY", "none": "NONE"}.get(tool_choice, "AUTO")
            params["tool_config"] = types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode=mode)
            )

        generation_config = types.GenerateContentConfig(**params) if params else None

        client = genai.Client()
        response = await client.aio.models.generate_content(
            model=config.model,
            contents=contents,
            config=generation_config,
        )

        # Walk the parts rather than the `.text` / `.function_calls` accessors: a Part is a
        # struct, not a tagged union, so those accessors flatten a mixed turn (`.text` warns
        # and returns only the text parts when a function_call is present) and neither exposes
        # `thought_signature`. EVERY part is carried (the array is the turn, echoed verbatim by
        # `_to_gemini_contents`); plain text → `content` and `function_call` → `tool_calls` are
        # views onto it for the harness.
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        provider_parts: list[dict[str, Any]] = []
        response_parts = _response_parts(response)
        for part in response_parts:
            provider_parts.append(_part_to_dict(part))
            call = getattr(part, "function_call", None)
            if call is not None:
                signature = getattr(part, "thought_signature", None)
                tool_calls.append(
                    ToolCall(
                        id=getattr(call, "id", "") or call.name,
                        name=call.name,
                        arguments=dict(call.args or {}),
                        # The signature rides on this part, so it belongs to this call ([I8]).
                        provider_fields=({"thought_signature": signature} if signature else {}),
                    )
                )
            elif getattr(part, "text", None) is not None and not getattr(part, "thought", False):
                text_parts.append(part.text)
            else:
                provider_parts.append(_part_to_dict(part))

        content = "".join(text_parts)
        parsed = None
        if schema is not None:
            parsed_obj = getattr(response, "parsed", None)
            if isinstance(parsed_obj, BaseModel):
                parsed = parsed_obj.model_dump(mode="json")
            elif parsed_obj is not None:
                parsed = parsed_obj
            else:
                parsed = loads_first_json_object(content)

        stop = stop_from_google(response)
        if (stop == "truncated" and response_parts
                and getattr(response_parts[-1], "function_call", None) is not None):
            # The output limit cut the last part mid-call: it is never run on what arrived
            # (row CAP; F-1, ledger ar-b6f9d331).
            tool_calls[-1] = tool_calls[-1].model_copy(
                update={"arguments_error": CUT_OFF_ARGUMENTS})
        elif stop == "refusal":
            # A refusal runs no call of its response (review R1; Anthropic's "a refusal can cut a
            # tool_use off mid-input, so never execute that turn's tools", claude-api skill,
            # shared/tool-use-concepts.md, holds for Google's SAFETY and other refusal reasons).
            tool_calls = [call.model_copy(update={"arguments_error": REFUSED_TURN_ARGUMENTS})
                          for call in tool_calls]

        usage = getattr(response, "usage_metadata", None)
        return ModelResponse(
            content=content,
            parsed=parsed,
            tool_calls=tool_calls,
            provider_parts=provider_parts,
            usage=_gemini_usage(usage),
            stop=stop,
            has_unresolved_server_tool=_has_unresolved_server_tool(response_parts),
            raw=response,
        )

# `auto_research.models` — provider abstraction & registry

## Purpose
Resolves an agent role (e.g. `reviewer`) to a configured group of LLM calls,
using `config/models.yaml`. Hides the per-provider SDK differences behind a
thin common interface so a capability-compatible role group can use any of the six configured
providers by editing YAML alone
([CLAUDE.md §6](../../../.claude/rules/models.md#6-config-driven-model-registry)).

## Architecture
- `types.py` — provider-neutral Pydantic models, `ModelHandle`, and
  `ModelGroupHandle`.
- `registry.py` — loads and validates `config/models.yaml`; exposes
  `load_registry()` and `resolve(role)`.
- `providers/` — one adapter per vendor. SDK clients are imported only inside `call()` so
  importing the package does not require credentials or make network calls. Anthropic and
  Google each have their own wire logic; the four vendors that speak the **OpenAI Responses
  dialect** (OpenAI, DeepSeek, Z.AI, Alibaba Model Studio) share `_responses.py` and differ
  only by a `ResponsesVendor` descriptor in their own module, beside that vendor's citations.
  The split mirrors `_media.py`: mechanics shared, policy per vendor. **Every chat adapter but
  Google's streams its call** (`providers/_streaming.py`, ruled 2026-12-01 after a Qwen call stalled
  36 min on non-streamed 300 s attempts): a long-thinking answer arrives as events, so a dead
  connection shows as silence, never as a cut-off request. Each attempt has two limits, both in
  `orchestration.yaml` (`env.model_call_timeouts`): **silence** (`model_silence_timeout_s`, 120 s,
  the client's timeout on every phase: no byte for that long raises the SDK's timeout) and a
  **backstop** (`model_attempt_timeout_s`, 3600 s, on the whole attempt: a 128000-token Anthropic
  answer at 40 tokens/s is ~53 min; review R2). Both are transient for
  `retry.py`, as is a stream that closes before its terminal event, but an attempt cut by the
  backstop is retried at most once (`retry._BACKSTOP_RETRIES`; user ruling 2026-12-02), and a
  reader names it as its limit, "the call ran past its 15-minute limit", likely to recur
  (`units.spawn.failure_reading`; the co-lead's failure is counted, never refunded). Both
  clients keep the SDK's own retries off (`max_retries=0`, Anthropic's since 2026-12-02), so the
  outer `retry.py` policy is the only owner of retries and records their cooldowns, honouring a
  vendor's `retry-after` (`retry.retry_after_s`: `retry-after-ms`, else `retry-after` seconds or
  HTTP date), capped at `provider_retry_max_cooldown_s`, else its own backoff. An attempt that
  fails after its stream started (silence, backstop, an error event) carries the usage the stream
  reported as `billed_usage` (`_streaming.bill_partial`), booked by `traced_model_call` as a
  `cost.call` marked `failed_attempt`. Each SDK client is closed when its call ends (`async with`).
  Alibaba's Responses session cache is enabled on every Qwen request through its documented
  `x-dashscope-session-cache: enable` header; live schema tests also mark their stable prefixes.
- `keys.py` — the per-provider API-key pool, its rotation rule (Anthropic and OpenAI), and
  `resolve_key`, the single resolution every actor uses to pick the key it authenticates with.
- `logins.py` — the vendor login an official agent harness signs in with before its keys (row
  AUTH): `resolve_credential`, the refused-login state, the Codex login file and its copies, the
  launch check `harness_logins`.
- `retry.py` — one chokepoint for provider failures, with **two** answers because there are
  two kinds: *wait* for provider capacity (529/5xx/connection), *switch keys* for a quota of
  the key itself (429 rate limit, spent credit balance).
- `ModelHandle.call()` calls into `auto_research.observability` to add optional
  LangSmith tracing and append a per-call cost ledger row.

## Interfaces / Contracts
- `config/models.yaml` must define the required roles (`REQUIRED_ROLES`): `reviewer`,
  `analyst`, `librarian_io`, the authoring roles `coder` and
  `analyst_colead`, `status_monitor`, and `overseer` (every run's seat since row ON, called at the
  first spawn; its role resolves in every configuration). Each role maps to `members`, a non-empty list of model
  configs. Compaction has no role: it is a fork on each seat's own model
  (`prompts/session_compactor.md` is the fork's instruction).
- Model identifiers and per-role parameters live in YAML, not Python source.
- **A member's media capability is its model's entry in `config/model_capabilities.yaml`** (Z1d,
  user ruling 2026-11-04; partly reverses A1), read by `providers.media_capability(config)`; the
  builders write each entry from the vendor's documentation and the adapters trust it. Never a
  member flag (`vision`/`documents` retired; the registry refuses them as unknown keys).
- **The model-input sanitiser** (`models.sanitise.sanitise`, A2, CLAUDE.md §9.3.9) runs inside
  `ModelHandle.call()` on the whole normalised request before any adapter sees it: every figure
  and document in a user message (a task's, a peer's, the history seed's), in a tool result, and on
  the call-time `images=` / `documents=` channel, judged against the member's capability:
  - a medium the member takes natively passes untouched (the same object, so the request is
    byte-identical to what it was);
  - a document for a member with no native document channel becomes the local parse
    (`_doc_parse.parse_document`): an `[extracted document]` note with the text, in place where
    the document rode, plus its figure crops when the member takes images;
  - an image for a text-only member, or a document the parser cannot read, is withheld: a
    `[withheld]` / `[unavailable]` note the model reads names it (a figure by its receipt handle,
    `FigureRef.receipt`, when it has one, A3) and asks the peers whose members take images
    (`viewers=`, which `_react_loop` passes from the seat's channel, A2) to look at it with
    `view_receipt`; with no viewer named it states the fact alone.
  Call-time media the member cannot take natively arrive as one trailing user message. The same
  input gives the same output (fixed notes, the parse read from its content-keyed cache, a failed
  parse remembered), so a replayed turn keeps the prompt cache. The adapter keeps only the volume
  limits. For a member without native documents the sanitiser runs in a worker thread
  (`asyncio.to_thread`, A3), so a first Docling parse (~40 s) leaves the event loop free; parses are
  serialised by `_doc_parse._PARSE_LOCK`. A cancelled call (`/stop`) returns at once while its parse
  thread runs to completion (a thread cannot be cancelled; the cache stays whole, the manifest is
  written last), so process exit can wait up to one parse.
- `ModelHandle.call()` accepts text messages, optional `FigureRef` images and optional
  `DocumentRef` attachments, and documents nested in a tool result. A document a tool opened
  rides that result (`ToolResultPart.documents`, R2): Anthropic nests a `document` block in the
  `tool_result` content ("Example of tool result with documents", handle-tool-calls), Responses
  vendors put an `input_file` in the user item right after the `function_call_output` items,
  Google a part after the function response — so it is sent once, at its place, inside the cached
  prefix. A vendor that reads a document only as locally extracted text gets the parse at that same
  place (A2; the R2 residual of re-sending it at the end of every call is gone). Call-time `documents=` (a tool-less structured call) stay where they were: first
  after `system` on Anthropic, last elsewhere.
- **Figures carry pixels at the multimodal boundary, two ways.** A `FigureRef`'s
  bytes are loaded and base64'd into a native image block only inside the adapter —
  never elsewhere (figures otherwise travel as lightweight references). (1) **Cross-agent
  figures** (a peer's plot, a child's figures its parent must see) have no tool-turn
  in this conversation, so they ride the call-time `images=` channel, appended at the end.
  (2) **A tool's own figures** (`ToolResultPart.figures`, set by the ReAct loop) render
  **inline at their tool-result turn**, so they replay in place every round and fall inside the
  cached prefix as the loop grows (the model keeps *seeing* its plots, and the terminal report
  call that replays the trajectory does too). **The exact shape is per-vendor and is a declared
  decision, not a shared default** — see the table below; the neutral `ToolResultPart` carries
  references and imposes no arrangement.

  | Vendor | A tool's figures go | Why, from that vendor's own reference |
  |---|---|---|
  | Anthropic | **nested inside `tool_result.content`** | `content` takes "a list of nested content blocks … `text`, `image`, `document`, or `search_result`", with a worked *"tool result with images"* example. **Required**, not merely allowed: when the same assistant turn has an unresolved `server_tool_use`, "that message must contain nothing except the `tool_result` blocks", and "Adding anything after the `tool_result` blocks in that user message, such as text, ends the assistant turn … the request then fails with a 400". A following message is still "anything after" — that cost a run $42.11 on 2026-09-10. Nesting also keeps the separate rule that a text block *beside* the results invites the 2-3-token empty turn. Limit-neutral: "All `image` blocks in the request count toward this threshold, including … images nested inside `tool_result` content" |
  | OpenAI | a `user` item after the `function_call_output` | `output` **may** be an array ("For functions that return images or files, you can pass an array of image or file objects instead of a string"), but OpenAI publishes no counterpart to the "only `tool_result` blocks" rule, its input is a flat item list rather than paired messages, and no failure has been observed on the current shape (548 requests in one measured leg, one carrying 18 image blocks). Left as-is deliberately; 8-20 parts in one output is undocumented and has no published example |
  | Alibaba | a `user` item after the `function_call_output` | `function_call_output.output` is typed "(string, required)" with no array variant, and image parts are legal only inside a `user` item. Bundling would violate a published type. Its one ordering rule — a `function_call_output` "must immediately follow its corresponding function_call message" — is why the image item comes strictly after, never between |
  | Z.AI | a `user` item after the `function_call_output` | Publishes no Responses item-level reference at all; its only documented tool-result schema (Chat Completions `tool` role) is string-only. Silence is not permission |
  | DeepSeek | a `user` item after the `function_call_output` | Its reference documents `input_image` parts inside `function_call_output.output` for `deepseek-flash`; the shared Responses placement (a following `user` item) is also legal there ("allowed in `user` / `developer` messages") and is what this adapter sends |
  | Google | a `user` `Content` after the `functionResponse` | Its nesting is a different mechanism — `FunctionResponse.parts[].inline_data`, "available for Gemini 3 series models", and `FunctionResponsePart` has no text variant so a caption cannot travel with the image. Out of every figure-receiving seat anyway ([I8]) |
- **Provider-native context editing (Anthropic, beta — the context-pressure valve for long
  loops).** On the `cache_prefix` paths (the ReAct tool loop and the terminal report call),
  when `context_mgmt_enabled` (`orchestration.yaml`, read via `env.context_editing_config`),
  the Anthropic adapter routes through `client.beta.messages` and attaches a
  `context_management` block (`clear_tool_uses_20250919`): once a request crosses
  `context_mgmt_trigger_tokens` input tokens, Anthropic clears the *oldest tool results*
  server-side (keeping the last `context_mgmt_keep_tool_uses`, clearing at least
  `context_mgmt_clear_at_least_tokens` per pass so the unavoidable cache-prefix invalidation is
  amortized), with their arguments when `context_mgmt_clear_tool_inputs`, and never the tools in
  `exclude_tools` (the configured names this request declares, plus the tool-search tool when the
  request defers tools, so discovery blocks survive). Provider server compaction is off on every vendor (B5b,
  user ruling 2026-11-19): no request carries a `compact_*` edit or OpenAI's `context_management`
  compaction; the runtime compacts with its own class-based mechanism (`harness/DOCS.md`). A
  response that still carries a `compaction` block is read as before (`usage.iterations` billed,
  `_context_edits` reports it) and recorded by the harness as an anomaly (`*.server_compaction`).
  The compaction fork uses the same structured-output paths as every schema call, with the seat's
  tools declared and `tool_choice="none"`: Anthropic `output_config.format` (the SDK's transform) + tools
  + `{"type": "none"}` (thinking on); OpenAI and DeepSeek strict `text.format` + tools + `"none"`;
  Google `response_schema` + `FunctionCallingConfig(mode="NONE")`; Z.AI and Alibaba the synthetic
  emit tool under `"auto"` (`schema_via_tool`, their real tools refused by the instruction only; the
  harness reads `parsed` and runs no call the fork makes). The applied-edits report is normalized onto `ModelResponse.context_edits` and
  surfaced by `AgentRole` as a `<role>.<action>.context_edit` monitor event. Every other call
  (no `cache_prefix`, or disabled) stays on the non-beta namespace, byte-identical to before —
  minimal blast radius. Tool-result clearing is Anthropic-only. This is a *context-window pressure
  valve, not a cost lever*: with
  prompt caching raw history is cheap and any clear breaks the cached prefix. **Live-verified
  2026-07-28** (its live cell retired 2026-12-08: off by ruling B12): the beta path cleared tool results and
  reported them on `context_edits`, and structured output still parses on the beta namespace.
  Clearing ships **off** (`context_mgmt_enabled: false`, ruling B12: each new clear rewrote the
  whole prompt cache, measured).
- **Provider-native tool search / deferred tool loading** (`tool_search_enabled` in
  `orchestration.yaml`, read via `env.tool_search_config`). A tool arriving with
  `defer_loading: true` (every `research_toolkit` tool — see `sandbox/DOCS.md`) is withheld from
  the model's context; the adapter declares the provider's server-side search tool (Anthropic
  `tool_search_tool_bm25_20251119`, OpenAI `tool_search` on gpt-5.4+; Google has no equivalent
  and keeps every tool resident). On discovery the definition is appended inline in the
  conversation **tail**, so the cached prefix is untouched and the tool stays callable for the
  rest of the conversation without re-searching. Three consequences the adapters implement:
  the Anthropic `cache_control` breakpoint moves to the last **non-deferred** tool (a deferred
  tool carrying it is a 400); discovery blocks ride on `ModelResponse.provider_parts` and are
  replayed verbatim, since the API re-expands referenced definitions from history each turn; and
  a reference resolves only against a **declared** tool, so every request that replays a
  trajectory declares its tools — the terminal compose with `tool_choice="none"`. Providers
  differ in what stays resident: Anthropic hides a deferred tool entirely, OpenAI
  keeps its name and description and withholds only the parameter schema. The Anthropic search
  tool is declared as the dated `type` beside its **undated** `name`
  (`anthropic_search_tool_name` derives one from the other; a mismatch is a 400). **Live-verified
  2026-07-28 on both providers** (`tests/test_live_tool_search.py`): resident input 19,074 →
  3,789 tokens (OpenAI) and 35,208 → 9,003 (Anthropic) on the real manifest, the model searched
  and called the discovered tool, and a measured three-turn probe confirmed the expanded
  definition falls **inside** the conversation cache breakpoint (cache-read at 0.1× thereafter) —
  the one behaviour no provider documents. Ships enabled (`tool_search_enabled: true`).
- **Multimodal request guards ([V-5], `providers/_media.py`).** Every request that carries figures
  or documents passes through one media plan, computed once per call, over the **whole** request:
  the figures replayed inline through the conversation, this call's `images=`, and its `documents=`.
  Being stateless is what makes that possible — the adapter holds everything before it sends, and
  provider limits are defined over exactly that set. Each adapter owns its own `_LIMITS`
  (`MediaLimits`), every field quoting the provider doc it comes from, because the limits differ
  enough that a shared cap would be wrong for any two of them:

  | | Anthropic | OpenAI | Google | Alibaba | Z.AI |
  |---|---|---|---|---|---|
  | image mimes | jpeg/png/gif/webp | png/jpeg/webp/gif | png/jpeg/webp/heic/heif | jpeg/png/webp | jpeg/png |
  | max images | 100 (600 above a 200k window) | 1500 | 3600 | 250 (Base64) | — |
  | >20 blocks ⇒ stricter edge | **2000 px** (page: 3,000; 2677 px refused, run 8c75990e) | — | — | — | — |
  | max edge | 8000 px | — | — | — | 6000 px |
  | max bytes/image (base64-encoded) | 10 MB | — | — | 13.3 MB (10 MB raw) | 5 MB |
  | max request | 128 MB | 512 MB | **20 MB inline** | 16 MiB (DashScope domain) | — |
  | documents | PDF ≤100 pages per request, summed (600 at 1M) | ≤50 MB | within 20 MB | parsed | parsed |
  | shape | — | — | — | sides >10 px, ≤200:1; above 3840x2160 JPEG/PNG only (WebP re-encoded) | — |

  Checks apply in order — mime, count, pages, per-item bytes, dimensions, then the whole-request
  payload budget, which evicts **oldest-first** (the current turn's evidence is what the model is
  reasoning about) against the ceiling **minus the request's non-media weight**. That reserve is
  what makes the whole-request rule real: Anthropic states both of its document limits are *"on
  the entire request payload, including any other content sent alongside PDFs"*, so budgeting
  media against the full ceiling admits a request the provider refuses (a live 413 with 42 KB of
  headroom left for the conversation). Each adapter measures its own with `nonmedia_weight` and
  passes it as `reserved_bytes`. An image that breaches a dimension or byte limit is **resized**;
  a document,
  which cannot be, is **withheld**. Either way the block is replaced by a model-visible note naming
  the file and the reason — never a silent absence, which is what invites invention.

  **A vendor with no usable file channel gets the document assembled locally instead** (by the
  model-input sanitiser since A2, no longer inside this adapter).
  `ResponsesVendor.accepts_inline_documents` declares whether a vendor takes the inline base64
  `input_file` part this adapter builds. It is a wire fact of the vendor's dialect (which model
  reads PDFs is the capability table's), read from that vendor's own reference, defaulting `True`
  (the OpenAI shape). `False` for Alibaba — its Create-a-response
  reference accepts `input_file` by **`file_url` (a public URL) only** — neither `file_data` nor
  `file_id` — and restricts PDF input to `qwen3.5-ocr`; our papers are local files, and publishing
  one to obtain a URL is not something a run may do — and for DeepSeek (file input unsupported, its
  Responses reference) and Z.AI (no document route documented on this dialect).

  What replaces it is not a downgrade invented for one vendor: Anthropic and OpenAI both ingest a
  PDF as *text plus a rendered image per page* by their own documentation, so `_doc_parse` builds
  the same two channels where the vendor does not. Docling **renders** the page and crops the
  region its layout model detected — the reason a *vector* plot survives, where pulling embedded
  rasters recovers almost nothing (measured on Krawczynski et al. 2022: 11 of 15 figure pages
  carry no embedded image at all, because matplotlib/TikZ/R emit path operators, not image
  XObjects).

  Three properties keep it honest. The crops are added to the request **before** the adapter plans
  it, so they are counted, budgeted and evicted like any other image rather than bypassing the
  guard. The extracted text is ordinary message text, so `nonmedia_weight` reserves it. And a parse
  failure names the document unread rather than letting it look empty — "I
  received nothing" and "I received an empty paper" invite different and equally wrong inferences.
  Results are cached on disk under `<runtime_dir>/parsed_docs/<sha256>/` (text, figure PNGs, and a
  manifest naming the Docling version and `images_scale`), because a ReAct loop re-sends its
  attachments every turn and the paper this was built for takes ~40 s to parse. A resize
  changes only the transmitted copy: the artifact and its `FigureRef.sha256` are untouched, so the
  provenance chain still points at the file a human reproduces. **Nothing is downscaled unless a
  limit would otherwise be breached** — providers already resize server-side to their processing
  tier and bill the smaller version, so client-side downscaling saves no tokens and would cost real
  fidelity on a hi-res-tier model.
- `ModelRegistry.resolve(name)` returns a `ModelGroupHandle`; callers choose a
  member with `member(name)` or iterate through `handles`. `name` is a role or one member of it,
  `<role>/<member>` (a group of that member alone, its `role` the role's): the one resolution every
  reader of a seat's or a spawn's `model` goes through (row 6a M); member names are unique in a role
  and hold no `/` or space (`RoleModelGroup`, `RoleModelConfig.name`).
- **Native structured output and function calling.** `call(..., schema=Model)`
  requests provider-native **structured output** (OpenAI Responses `text.format`
  json_schema, Google `response_schema`, Anthropic `output_config.format` = `anthropic.output_format(schema)`, the SDK's own transform, parsed after the stream by `anthropic._parsed` as the SDK's parse does);
  the parsed object is returned as a dict in `ModelResponse.parsed`.
  **Send side — schema:** Anthropic uses the SDK's own schema transform (`to_json_output_format`), but OpenAI
  and Google hand-build their strict schema (`_strict_json_schema_format`,
  `_to_gemini_schema`) rather than using the SDK's own `parse` conversion, because
  that conversion keeps `format: path` and `default` values which OpenAI/Gemini strict
  mode reject (verified: all five structured schemas would 400). **Receive side —
  parse:** OpenAI and Google deserialize with `providers/_json.loads_first_json_object`,
  which takes the *first complete JSON value* and tolerates any leading/trailing content
  a reasoning model may append (a bare `json.loads` on that surplus crashed a live run,
  2026-07-20); it returns `None` when no JSON is present so the structured-retry loop
  re-prompts instead of raising.
  `call(..., tools=[...], tool_choice=...)`
  requests provider-native **function calling**; the model's tool calls are
  returned in `ModelResponse.tool_calls`. `schema` and `tools` **may be declared
  together** — live-verified on all three providers 2026-08-04 and sent together through these
  adapters since 2026-08-06; the model then either calls a tool or emits the structured answer.
  `tool_choice` is `"auto"` / `"required"` / `"none"`, where **`"none"` keeps the declarations
  and forbids a call** — the terminal-compose shape, so a replayed trajectory's items still
  resolve against declared tools. Each tool is
  a provider-neutral dict `{"name", "description", "input_schema"}`. There is no
  prompt-injected JSON schema; a caller validates the parsed dict with Pydantic (the compaction
  fork asks once more for a missing section, `agents.compaction`).
- **`ModelResponse` is the neutral assistant turn, in both directions** — the analogue of
  Anthropic `Message.content`, OpenAI `response.output` and Google `Content.parts`. An adapter
  returns it and `_react` appends it straight back, so the turn replayed is the turn received
  rather than a re-typed copy (both 2026-08-03 run-killers were fields lost in such a copy).
  `content`/`tool_calls`/`parsed` are the interpreted views the harness acts on; everything else
  the provider authored rides verbatim on `provider_parts`, an **open** set — the installed
  `anthropic` `ContentBlock` union already lags its own docs, so an allowlist would be stale on
  arrival. The neutral conversation therefore splits by **authorship**: `ModelMessage` and
  `ToolResultMessage` are ours and we own their shape; `ModelResponse` is the provider's and we
  carry it whole. **Carry on ingest; the adapter decides what is legal to send** — see the
  per-provider replay rules below.
- **Usage is the vendor's object, counted for display** (user rulings 2026-12-02: billing belongs to
  an external service): each adapter keeps the vendor's usage object as JSON on
  `ModelUsage.vendor` (`_json.usage_json`), what litellm prices (`observability.costs`), and maps it
  to the five counts for metrics and the ledger: `anthropic._anthropic_usage`,
  `_responses._responses_usage` (the one mapping of an OpenAI-dialect Responses usage, shared with the
  Codex unit and the Codex coder: fresh input = `input_tokens` − `cached_tokens` −
  `cache_write_tokens`, OpenAI's cache writes being a subset of its input), `google._gemini_usage`.
  `_responses.codex_response_usage(params)` reads one Codex response's usage from its
  `rawResponse/completed` (OpenAI's object verbatim in `usageMetadata.metadata`, else Codex's
  breakdown), `_responses.codex_breakdown_usage(breakdown)` maps Codex's breakdown (a fork's thread,
  a rollout) back to the OpenAI object it was read from. No member carries a price.

### API-key fallback (rate limits and spent balances)
A second key is optional; set `ANTHROPIC_API_KEY_FALLBACK` beside `ANTHROPIC_API_KEY` and
a key-scoped failure switches to it **immediately** instead of cooling down. The design
turns on one distinction:

| Failure | Whose quota | Answer |
|---|---|---|
| 429 `rate_limit_error` | the key's (per **organization**) | rotate — a different org's key is not rate-limited |
| 403 `billing_error`, or a 400 naming the credit balance | the key's | rotate — waiting never refills a spent balance; before this it **killed the run** |
| 529 `overloaded_error`, 5xx, connection drops | Anthropic's capacity | cool down (unchanged) — every key sees the same outage |
| 401 `authentication_error` | — | neither; a revoked key is a configuration fault a human must see |

- Rotation costs **no cooldown and no retry budget** — there is nothing to wait for — and
  offers each key at most once per call; once exhausted the same exception falls through to
  the existing cooldown/raise path, so a 429 on every key still waits and a balance spent on
  every key still raises honestly.
- The live key is **process state**, so rotation is bidirectional *across* calls: a
  per-minute bucket refills on one key while the other is in use and neither is stranded.
- **A spent balance retires that key for the process; a rate limit never does**
  (`is_exhausted_key_error` splits the two, `KeyPool.retire_active` applies it). The two
  quotas differ in whether they refill, and bidirectional rotation is only safe for the one
  that does: without retirement, a run whose primary is out of credit rotates *back* onto it
  the first time the fallback hits a routine 429, and since a balance error is non-transient
  that dead key's 400 becomes the exception that raises — a one-minute wait turned into a
  dead run, strictly worse than having no fallback at all. Retirement is process-scoped, so a
  topped-up key is live again on the next run. Pinned by
  `test_a_dead_primary_does_not_turn_a_fallback_rate_limit_into_a_fatal_error`.
- `AsyncAnthropic(api_key=active_key(ANTHROPIC))` and `AsyncOpenAI(api_key=active_key(OPENAI))`
  — read explicitly, because each SDK resolves its `*_API_KEY` once per client and the live key
  may no longer be that value.
- The coder is a **separate process** (Claude Agent SDK), so `merge_flow._with_live_anthropic_key`
  stamps the live key onto its environment — and only after a rotation, leaving the common
  path byte-identical. A session already in flight keeps the key it launched with.
- Each switch records one `provider.key_rotation` monitor event (level 3) naming the slot
  (`primary`/`fallback1`), never the key value.
- **The fallback must be a different Anthropic organization to relieve a 429** — rate limits
  are per-organization, so a same-org second key rotates onto the same exhausted bucket.
  `check_api_key_fallbacks` (preflight) cannot see the org; it rejects only what it can
  prove useless: a blank fallback, one identical to the primary, or one set without a primary.

### The login before the keys (row AUTH, user rulings 2026-12-05)
An official agent harness (claude-agent-sdk, openai-codex; the units and the coder) authenticates
in order: its vendor's login (the user's subscription), the primary key, the fallback key. Only a
model on **its own vendor's** harness takes a login: an Anthropic member on `claude-agent-sdk`, an
OpenAI member on `openai-codex` (`sandbox/coder/harness.py` `HARNESS_ENDPOINTS` value `None`). Every
other pairing (DeepSeek, Z.AI, DashScope on openai-codex, the configured coder included) and every
member on `auto_research` reads no login and passes none.

| Harness | The login | Where it comes from (cited) |
|---|---|---|
| claude-agent-sdk | `CLAUDE_CODE_OAUTH_TOKEN`; the child gets the token and **no** key variable | `claude setup-token` (code.claude.com/docs/en/authentication, "Generate a long-lived token"; "Authentication precedence" ranks `ANTHROPIC_API_KEY` above the token) |
| openai-codex | `<runtime_dir>/logins/openai-codex/auth.json`; each session a 0600 copy in its own `CODEX_HOME`, `cli_auth_credentials_store="file"`, `forced_login_method="chatgpt"` | `CODEX_HOME=<it> codex login --device-auth` (learn.chatgpt.com/docs/auth); a newer `last_refresh` written back under a lock ("do not share the same file across concurrent jobs", learn.chatgpt.com/docs/auth/ci-cd-auth) |

- A refusal the runtime reads from its own signals (Claude: `ResultMessage.api_error_status`
  401/403/429, `AssistantMessage.error` `authentication_failed`/`billing_error`/`rate_limit`, a
  `RateLimitEvent` `rejected`; Codex: `codexErrorInfo` `unauthorized`/`usageLimitExceeded`, the reset
  from `account/rateLimits/updated`) blocks the login (`refuse_login`): `unauthorized` for the process,
  `usage_limit` until its reset (a Claude 429 with no `RateLimitEvent` reset: for the process, R8);
  the session goes on on the key (`harness.runtime.LoginRefused`, `harness/DOCS.md`). A refusal is never
  account-wide while a key remains, and always account-wide when none does, whatever its reason or
  status (a subscription is a shared account; main's ruling R6, `harness.loop.ModelCallFailed`).
- The coder (main's ruling R8): both coder backends block the login on the same signals
  (`refuse_login`), so the next coder session resolves the key; a coder turn is not failed over
  mid-turn (its refused turn reaches the holder as the harness's error text).
- Measured on Codex 0.171 (row AUTH probe, offline): `forced_login_method="chatgpt"` refuses a live
  `account/login/start apiKey` ("API key login is disabled. Use ChatGPT login instead."); without it a
  file store writes the key into `auth.json`; `preferred_auth_method` is ignored (its stderr). So a
  Codex session fails over in a new app-server on the key (main's ruling B), and the setting is gone.
- A Codex login staler than `codex_login_refresh_days` (orchestration.yaml, default 4) is refreshed
  once at launch in one jailed app-server over the login home (`account/read {refreshToken: true}`); a
  refresh that fails is a `PreflightWarning` when every matched OpenAI member also has a key, a refusal
  when the login is a member's only credential (main's ruling R7). Not yet run against a real login.
- Each session's Codex copy is written back and removed at close (`retire_codex_copy`), and a copy a
  dead process left is written back before its home is pruned or seeded (review #8, #9).
- The ledger names the credential, never a value: `session.open` and `coder.session_start` carry
  `credential` (`login|primary|fallback1`) and `billed` (`subscription|api`); `cost.call` carries
  `billed`.

## Dependencies
- External: `anthropic`, `openai`, `google-genai`, `pyyaml`, `pydantic`, `httpx` and `httpx2`
  (the vendor SDKs' HTTP library, installed with them; error classification in `retry.py`).
- Internal: `auto_research.env` (`provider_retry_policy` — the transient-retry knobs;
  `model_call_timeouts` — the streamed call's two limits).
  `keys.py` depends on nothing but the standard library, so the pool is safe to read from
  any layer.
- `schema_limits` imports `anthropic.lib._parse._transform` through the Anthropic adapter (the SDK's
  own output-schema transform).
- Imported by: `auto_research.agents`, `auto_research.observability`,
  `auto_research.preflight` (`check_api_key_fallbacks`), `auto_research.sandbox.merge_flow`
  (the coder's environment).

## Dictionary-level reference
- `ProviderName` — literal provider label accepted in `config/models.yaml`: `anthropic`,
  `google`, `openai`, `deepseek`, `zai`, `dashscope`. All six back a chat adapter as of
  2026-08-24.
- `CHAT_PROVIDERS` — the providers with a real adapter; anything outside it resolves to a
  `HarnessOnlyProvider`. Membership means a chat call *reaches* the vendor; role eligibility also
  requires the member's media and structured-output capabilities. Z.AI and Qwen reach schemas
  through function-tool arguments because their native strict-output path is unsuitable here.
  DeepSeek's V4.1-Flash (`deepseek-flash`) takes images and no document inline (a document only as a Files API
  `file_id`; the adapter sends the local parse; `deepseek-v4-pro` is no configured model, 2026-12-02); the 2026-08-25 text-only policy is retired (user ruling
  2026-11-04). Alibaba's current `qwen3.8-max` model page lists
  image, text, and video input.
- `ResponsesVendor` — one vendor's Responses-API policy: `name`, `limits` (its own documented
  `MediaLimits`), `base_url`, `key_env`, `supports_prompt_cache_key`, `cache_headers`, `supports_strict_schema`,
  `schema_via_tool`, `forces_tool_choice`, `strict_schema_formats`, `resolve_refs_in`,
  `supports_tool_search`, and `accepts_inline_documents` (a wire fact: whether its dialect takes
  an inline document). Which model takes what is the capability table's, never the vendor's.
  `cache_headers` are sent on every request; Qwen uses this to opt into Alibaba's session cache
  globally rather than depending on individual role call sites.
  **Reference resolution is per vendor AND per position** (`resolve_refs_in`), which is why it is
  a set of position names rather than a boolean. Measured 2026-08-24 at 5 draws per cell, every
  cell 0/5 or 5/5 with no variance:

  | vendor | `anyOf: [{$ref}, null]` | `items: {$ref}` |
  |---|---|---|
  | DeepSeek | **refused 0/5** | fine 5/5 |
  | Z.AI | fine 5/5 | fine 5/5 |
  | Qwen | fine 5/5 | **refused 0/5** |

  Qwen is what forced the shape: resolving its `anyOf` refs makes a *working* call fail 0/5, while
  its `items` refs must be resolved, so one vendor needs opposite treatment in two positions.
  Z.AI needs nothing at all. Resolving is therefore never a safe default and is applied only where
  a vendor is measured to need it.

  DeepSeek's rule is precise and was probed six ways: every `anyOf` branch must carry a literal
  `type`, checked *before* any reference is followed. The same refusal comes from the default
  endpoint, `/beta`, `/beta` strict function-calling, and all three `$defs`/`$def`/`definitions`
  spellings. Its docs list `anyOf` and `$ref` as supported and say nothing about the combination.

  "A compatibility layer cannot resolve a reference" is **not** a property any of them has; treat
  this as a measured table, never as a general rule.

  **No provider enforces JSON-Schema `pattern`.** Type, `required` and `additionalProperties` are
  enforced; a regex is advisory. Measured on Anthropic 2026-08-24 (it returned a plausible but
  wrong-length value for `FigureRef.sha256`), and DeepSeek's docs list `pattern` among the
  unsupported keywords. Harmless in production, where a `FigureRef` is built by a tool from a real
  file and a model only *cites* figures by index; it matters only where a model is asked to invent
  a whole record. A constrained field that a model must author is therefore validated by us, never
  by the provider.

  **Two routes to a structured answer.** Native decoding via `text.format` where
  `supports_strict_schema` holds (OpenAI, DeepSeek); otherwise `schema_via_tool` declares one
  synthetic tool whose parameters *are* the schema (Z.AI, Qwen). Both keep automatic choice and
  append a terminal emit instruction (`forces_tool_choice=False`): Qwen while thinking, Z.AI because
  it ignores a named `tool_choice` (measured 2026-08-27). A response containing
  both the emitter and a working-tool request is rejected as premature, allowing the role's
  bounded structured retry to make a clean attempt. The tool route is the mechanism Claude Code's and
  Codex's own editing tools are JSON-Schema functions, so it reaches a vendor whose `text.format`
  is a no-op. The emit call is consumed into `parsed` and never appears in `tool_calls`; the
  loop's own tools stay declared beside it so a replayed trajectory still resolves. A vendor with
  neither route raises rather than returning invented keys. Every flag defaults to the OpenAI behaviour and
  is turned off only with a citation. Which model takes images is its capability-table entry
  (`media_capability`); the vendor's `limits` are vendor-wide. DeepSeek's Responses endpoint
  "accepts images with the `deepseek-flash` model" (V4.1-Flash; the legacy names `deepseek-v4-flash`
  and `deepseek-v4-flash-vision-exp` are served by it) as `input_image` parts, and "File inputs are
  not supported" (api-docs.deepseek.com/guides/responses_api); its limits — 600 images, 8192 px per
  side dropping to 4096 at 15 or more, 32 MiB per image, 48 MiB body (guides/vision) — are the
  adapter's `_LIMITS` (Z1h). The 2026-08-25 text-only policy is retired. Alibaba's current `qwen3.8-max` page lists native visual understanding and
  image/text/video input.
  Qwen's `cache_headers` enables the vendor's session cache on every request; Alibaba documents
  that cache as disabled by default. Callers still mark stable-prefix paths with `cache_prefix`
  through the common interface so the intent remains explicit across providers.
- `media_limits(config: RoleModelConfig) -> MediaLimits | None` — the documented media ceilings a
  member's requests meet (Anthropic per window via `_limits_for`, Google's `_LIMITS`, a Responses
  vendor's `limits`), read without building a client; `None` for a harness-only vendor.
- `MediaCapability(images: bool, native_documents: bool)` and
  `media_capability(config) -> MediaCapability` (A2, Z1d) — what a member may be sent: its model's
  entry in `config/model_capabilities.yaml` (`models.capabilities.capability_for`), which the
  adapters trust. `images` is the entry's; `native_documents` is the entry's `documents` and false
  for a Responses vendor with `accepts_inline_documents=False` (a wire fact: Alibaba takes
  `file_url` only), whose documents the sanitiser sends as the local parse. A model with no entry
  raises `MissingModelCapability` naming the table; the launch preflight
  (`member_capabilities`) refuses such a member first. **This partly reverses A1** (user ruling
  2026-11-04): capability moved from the adapters' declarations into the config table the builders
  write from vendor docs; the members still carry no capability flag.
- `models.capabilities` — `ModelCapability(images, documents)`, `load_capabilities(path=None)`
  (keyed by `(provider, model)`, re-read when the file changes; a malformed entry raises),
  `capability_for(provider, model)`, `MissingModelCapability`, `check_member_capabilities()`
  (preflight: every `models.yaml` member's model has an entry; a config dir without the table, a
  duplicate key, an unknown provider or a malformed entry is refused naming it).
- `models.media_probe.check_member_media()` (async, preflight `member_media`, the last check, marked
  `not_run_after_failure = "not sent"`: not run once an earlier check failed, Z1e) — every distinct chat endpoint among the configured members (provider, model, `base_url`,
  `key_env`; a harness member such as the coder is skipped: it is never a `ModelHandle.call`) is
  sent one tiny PNG and one tiny PDF through the real `ModelHandle.call`, concurrently, each
  bounded by `PROBE_TIMEOUT_S` (180 s, retries included); the sanitiser shapes each request by the
  member's capability entry. Passes only when every call returns; the refusal names the endpoint,
  every member and role sharing it, the medium and the vendor's error (or "no answer within 180
  s"). Each call's cost lands on the ledger through the run's cost meter.
- `models.sanitise.sanitise(messages, images, documents, capability, *, viewers=()) ->
  (messages, images, documents)` — the model-input sanitiser above.
- `_media.media_load(messages) -> (images, base64_bytes)` — see the R2/R3 changelog entry.
- `responses_vendors() -> tuple[ResponsesVendor, ...]` — every Responses-dialect descriptor, so
  a check can hold a property across all of them instead of per adapter.
- `HarnessName` — the agent runtime driving a member, named by package: `auto_research` (our harness; the
  meaning of a member naming none), `claude-agent-sdk`, `openai-codex`. The `coder` must name an SDK; a unit
  member's (provider, runtime) pairing is checked at launch (`sandbox.coder.harness.check_unit_runtimes`); a unit granted the coding pipeline runs on `auto_research` until step 6. Legal `(provider, runtime)` pairs live in
  `sandbox/coder/harness.py`, checked at launch. `RoleModelConfig.runtime` is `harness or "auto_research"`;
  the media probe and the document-parse census skip a member whose runtime is not `auto_research`.
- `MessageRole` — one of `"system"`, `"user"`, or `"assistant"`.
- `ModelMessage(role: MessageRole, content: str)` — provider-neutral text
  message. Unknown fields are forbidden.
- `ModelUsage(input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
  reasoning_tokens=0, vendor=None)` — token usage in **non-overlapping** classes, for display,
  metrics and the ledger. `input_tokens` is fresh prompt tokens (Anthropic reports this directly;
  the OpenAI-dialect and Google adapters subtract the cached and written subsets from their reported
  total); `cache_read_tokens` served from cache; `cache_write_tokens` written to it; `output_tokens`
  includes reasoning/thinking; `reasoning_tokens` is its reasoning subset. `vendor` is the vendor's
  own usage object as JSON, what litellm prices; `None` for a usage known only by its counts (a test
  double).
- `ToolCall(id: str = "", name: str, arguments: dict[str, Any] = {}, provider_fields: dict = {},
  arguments_error: str | None = None)` — one provider-native tool/function call extracted from a
  model response. ``id`` is the provider tool-call id, used to correlate a result back to the call
  when replaying a ReAct trajectory. ``arguments_error`` is set when the argument string did not
  parse (Responses dialect), or to `CUT_OFF_ARGUMENTS` ("cut off at the output limit before its
  arguments were complete", row CAP) when the output limit cut the call: a response whose stop class
  is `truncated` marks its last output block when that block is a tool call (Anthropic, Responses,
  Google); in Responses an item's own `status` decides when it has one (`incomplete` cut,
  overriding a parse error's text; `completed` whole), the position rule reading only an item
  without a status; earlier complete calls stay unmarked. A response whose stop class is
  `refusal` (Anthropic `refusal`, Responses `content_filter`, Google `SAFETY` and the other refusal
  reasons) marks **every** call `REFUSED_TURN_ARGUMENTS` (review R1: "a refusal can cut a tool_use
  off mid-input, so never execute that turn's tools", claude-api skill,
  `shared/tool-use-concepts.md`). `harness_answer` answers such a call
  with an error result instead of running it.
- `ModelMessage(role, content, figures=[], documents=[])` — a text message; a user message may carry figures
  (the turn's first-call figures, a boundary transcript's newest sets), which every adapter renders
  after the text (Anthropic content blocks, Responses `input_image` items, Gemini parts) and the
  media plan counts (ruling B6: within a turn they stay at the same place on every call); `documents` likewise, after the figures — the latest round's documents after a segment
  boundary.
- `ToolResultPart(tool_call_id: str = "", name: str = "", content: str = "",
  is_error: bool = False, receipt: str | None = None, figures: list[FigureRef] = [],
  documents: list[DocumentRef] = [])` — one
  tool result fed back to the model; ``receipt`` names the output's text receipt (never sent). Carries both ``tool_call_id`` (Anthropic/OpenAI) and ``name`` (Google)
  so every adapter can build its native shape. ``figures`` are the figures the tool
  produced, carried as lightweight references at their own turn (so they persist in history
  and cache), distinct from the call-time ``images=`` channel used for cross-agent figures;
  ``documents`` the documents it opened, carried the same way (R2).
  **The wire shape is each adapter's declared decision, not a contract of this type** — see
  the per-vendor table above.
- `ToolResultMessage(role="tool", results: list[ToolResultPart])` — the neutral tool-result
  turn (ours). `ConversationMessage = ModelMessage | ModelResponse | ToolResultMessage`;
  `call(messages=…)` accepts the union.
- `ModelResponse(role="assistant", content: str = "", parsed: Any | None = None,
  tool_calls: list[ToolCall] = [], provider_parts: list[dict] = [],
  usage: ModelUsage = ModelUsage(), prompt_tokens: int | None = None, context_edits: list[dict] = [],
  raw: Any = None)` — one provider-authored assistant turn, used as both the return value and the
  replayed input turn. `usage` is what the call is billed; `prompt_tokens` the request's size as the
  vendor read it, set by an adapter whose usage is not that size (Anthropic: `message_start`'s input +
  cache read + cache write, since the final usage sums every pass of a server-side tool loop);
  `prompt_size()` is the size compaction reads (`prompt_tokens`, else the usage's prompt classes:
  one pass on every other adapter, OpenAI's hosted tool search included, measured 2026-12-02).
  `parsed` carries native structured output; `tool_calls` native function calls;
  `provider_parts` every part we do not interpret (Anthropic/Google carry the **whole** array —
  see the replay rules below); `context_edits` the provider-native context-management edits
  applied to this call (Anthropic `applied_edits`; empty elsewhere).
- **Per-provider replay rules, from each provider's documentation.** Anthropic: *"echo the
  assistant message exactly as received"*, and *"rebuilding the message or filtering out
  `redacted_thinking` blocks triggers a 400 error"*
  ([thinking-tool-workflows](https://platform.claude.com/docs/en/build-with-claude/thinking-tool-workflows))
  — so its adapter carries the whole content array and hands it back unfiltered and unreordered.
  Google, in stateless mode (ours): *"you MUST always resend all `thought` blocks exactly as they
  were received"* and *"should NOT remove or modify thought blocks"*
  ([thinking#signatures](https://ai.google.dev/gemini-api/docs/thinking#signatures)) — same
  verbatim echo, and a call's `thought_signature` rides on its own part, which is why it also
  lives on `ToolCall.provider_fields` for turns we synthesize. OpenAI documents pass-back as
  *recommended*, not required, plus *"ensure all items between the last user message and your
  function call output are passed into the next response untouched"*
  ([reasoning](https://developers.openai.com/api/docs/guides/reasoning)) — so its adapter carries
  every item except the two it rebuilds from our own state, projected into the accepted input
  shape at capture. **Parts are always carried; no request shape drops them.** The drop rule that
  used to fire when a request declared no tools is gone: it was inherited from the discovery-trim,
  where only a *tool-referencing* item was the problem, and applied to the whole list it orphaned
  the `function_call` items that replay unconditionally (`function_call … without its required
  'reasoning' item`, run-killer 2026-08-05). The dilemma it existed for — a block naming an absent
  tool is rejected, yet filtering those blocks out is what Anthropic's rule forbids — is resolved
  upstream instead: **a request that replays a trajectory declares its tools**, with
  `tool_choice="none"` when it must not call them. Only a turn we *synthesized* (a test fake) has
  no array to echo and is rebuilt from the interpreted views.
- `RoleModelConfig(name: str, provider: ProviderName, model: str,
  parameters: dict[str, Any] = {}, context_tokens: int | None = None,
  harness: HarnessName | None = None, base_url: str | None = None, key_env: str | None = None)` —
  one model member from YAML. `context_tokens` overrides the member's input limit, which is
  otherwise litellm's `max_input_tokens` (`observability.costs.context_window_for`); the Anthropic
  adapter reads that limit for its window-dependent ceilings (`anthropic._limits_for`: 600 images
  above a 200k window, 600 PDF pages at 1M). The
  last three are the **coder-role** fields and are ignored by chat roles: which runtime drives
  this model (`claude_sdk`/`codex` spellings renamed `claude-agent-sdk`/`openai-codex`, 2026-11-22), the endpoint it is reached at when the vendor is not the harness's native one, and
  the environment variable holding that vendor's key.
- `RoleModelGroup(members: list[RoleModelConfig])` — non-empty model group for
  one role.
- `ModelsConfig(roles: dict[str, RoleModelGroup])` — validated
  `config/models.yaml` shape.
- `ModelProvider` — async protocol implemented by provider adapters:
  `call(messages, config, *, schema=None, tools=None, tool_choice="auto",
  images=(), documents=(), cache_prefix=False) -> ModelResponse`. `schema` and `tools` are
  independent — one request builder per adapter sends whichever were given, and one extraction
  pass fills `content`/`parsed`/`tool_calls`/`provider_parts` from whatever came back.
  `tool_choice` maps to `"none"` (OpenAI) / `{"type": "none"}` (Anthropic) /
  `FunctionCallingConfig(mode="NONE")` (Google). `cache_prefix`
  asks the adapter to use the provider's native prompt-cache mechanism: Anthropic
  sets `cache_control: ephemeral` breakpoints on the stable prefix (system + tool defs)
  and the rolling conversation tail; OpenAI sets a `prompt_cache_key` (prefix caching is
  automatic); Google relies on implicit caching (no-op). `messages` may include
  prior `ModelResponse`/`ToolResultMessage` turns, which each adapter translates to native
  tool_use/tool_result blocks.
- `ModelHandle(role: str, config: RoleModelConfig, provider: ModelProvider)` —
  resolved callable handle for one role member. Method:
  `async call(messages, *, schema=None, tools=None, tool_choice="auto",
  images=(), documents=()) -> ModelResponse`. `schema` and `tools` may be combined.
  Every call is wrapped in
  `retry.call_with_transient_retry`, so transient provider failures are waited out
  here — the single choke point all roles share — before the exception can reach
  the unit's turn.
- `retry.is_transient_provider_error(exc) -> bool` — True for provider errors worth
  waiting out: HTTP 408/409/429/5xx (read from the SDK error's `status_code`,
  Anthropic/OpenAI, or `code`, Google genai; an error event inside a stream carries its type's
  status, `StreamErrorEvent`) and connection/timeout drops (`httpx.TransportError`,
  `httpx2.TransportError` — Anthropic's SDK raises it unwrapped when a stream drops or stalls,
  the silence limit's `ReadTimeout` among them — the SDKs' `APIConnectionError`, a stream closed
  before its terminal event `StreamInterrupted`, an attempt past its backstop `AttemptTimeout`).
  Auth/bad-request/other exceptions are not transient.
- `providers._responses._as_input_item(item)` / `_item_to_dict(item)` — a captured output item as
  the input item that replays it: serialised as the wire carried it (the SDK object's
  `to_dict(mode="json")`: API names, only the fields the response set, at every depth; no
  `async_`, no SDK-filled nulls; openai-python #3008, `tmp_probe_m1.md`), then kept to the keys the
  input type declares (drops output-only `created_by`); a null the API sent goes back as sent,
  a hosted tool search's null `call_id` included (accepted live, 2026-12-02).
- `providers._streaming` — the shared streaming mechanics. `StreamErrorEvent(message, *,
  status_code, type=None, code=None)`: a vendor's error event (or failed terminal event) inside a
  stream that opened with 200, `status_code` the status its type stands for in that vendor's
  documentation (`None`: none documented, not transient). `StreamInterrupted(ConnectionError)`: the
  stream ended before the vendor's terminal event. `AttemptTimeout(TimeoutError)`: an attempt past
  `model_attempt_timeout_s`. `timeouts() -> (silence_s, attempt_s)`, read per call.
  `within_attempt(attempt_s, run)` awaits `run()` under the backstop (a `TimeoutError` raised
  inside `run` that is not the backstop's passes as it is). `bill_partial(exc, usage)` puts a failed
  attempt's reported usage on `exc` as `billed_usage` (an existing one is kept).
- `providers.anthropic.MAX_TOKENS = 128000` — the output cap every Anthropic request carries (the
  Messages API requires `max_tokens`), the documented maximum of the configured models ("Max output
  128K tokens" for Claude Fable 5, Opus 5, Sonnet 5, platform.claude.com/docs/en/about-claude/models/
  overview); read by the adapter, the claude-agent-sdk runtime (`CLAUDE_CODE_MAX_OUTPUT_TOKENS`; the
  CLI lowers a value above a model's cap to the cap, code.claude.com/docs/en/env-vars) and
  compaction's output reserve (the forced line keeps min(128000, 20000) = 20000).
  `check_anthropic_max_output()` (async, preflight `anthropic_max_output`, right after
  `member_capabilities`): only Anthropic members on our own harness (`runtime == "auto_research"`;
  the claude-agent-sdk CLI lowers its cap to the model's itself, and a login-only SDK member holds
  no key), each distinct (model, key) asked once through the Models API with the member's own key
  (`keys.resolve_key(provider, key_env or the primary)`; `client.models.retrieve`,
  `ModelInfo.max_tokens`, platform.claude.com/docs/en/api/models; `anthropic.AsyncAnthropic` read
  at call time, closed after), under `retry.call_with_transient_retry` and within
  `media_probe.PROBE_TIMEOUT_S` (180 s), retries included; a maximum below `MAX_TOKENS`, an error,
  or no answer within the bound refuses the launch naming role, member and model (and both
  numbers); an answer without the field is a `PreflightWarning`. `_stream(messages_api,
  request, seen)` sends one request through the SDK's `messages.stream`
  and returns the accumulated message: no `message_stop` → `StreamInterrupted`; an `error` event →
  `StreamErrorEvent` with `_ERROR_STATUS[type]` (the errors page's type → status table);
  `usage.iterations` on `message_delta` kept on the final usage (the non-beta accumulator drops it);
  `seen["prompt_tokens"]` the request's size from `message_start` (the adapter's
  `ModelResponse.prompt_tokens`), `message_delta`'s cumulative usage billing only.
- `providers._responses._stream_response(client, request)` — one Responses request with
  `stream=True`; returns the response its terminal event carries (`response.completed`,
  `response.incomplete` or `response.failed`, each keeping its status as the unstreamed call
  returned it: a failed one reads as a `transient` stop), the items of `response.output_item.done`
  when that response has no `output`; an `error` event (flat, or nesting an `error` object, which
  the SDK raises as a bare `APIError`) → `StreamErrorEvent` with `_STREAM_ERROR_STATUS[code]`
  (`rate_limit_exceeded` 429, `server_error` 500); no terminal event → `StreamInterrupted`.
  Reading stops at the terminal event. Measured live 2026-12-01 (row M1): OpenAI sends bytes at
  most 5 s apart through 94 s of reasoning, Anthropic at most 30 s apart (its `ping`s) through
  163 s, Qwen streams its reasoning text; all far under the 120 s silence limit.
- `providers.output_limit(config) -> int | None` — the output cap the member's adapter sends:
  `MAX_TOKENS` for Anthropic, `None` elsewhere (compaction's output reserve then takes its 20k
  default).
- `RoleModelConfig.parameters` refuses `stream`, `max_tokens` and `max_output_tokens`
  (`types._ADAPTER_OWNED_PARAMETERS`): every call streams, Anthropic's cap is the constant, and no
  member carries an optional output cap (rulings 2026-09-02, 2026-12-01). Benchmark configs that
  still set one (parked `author_bench`, `gate_bench`) are refused at their next run.
- `retry.is_key_scoped_provider_error(exc, provider) -> bool` — True when the failure is a
  quota of the API **key**, not of the provider, judged in **that provider's own vocabulary**
  (`retry._PROVIDER_KEY_ERROR_RULES`, each entry citing the provider's error documentation).
  Anthropic: HTTP 429, a `type` of `rate_limit_error` or `billing_error`, or a message naming
  the credit balance. OpenAI: any 429, which is how it reports every key quota it has. False
  for 529/5xx and connection drops (provider capacity — identical on every key), deliberately
  for 401 `authentication_error`, and for any provider with no cited rules. `provider` is
  required with no default: defaulting it would apply one provider's mapping to another,
  which is the specific error the table exists to prevent.
- `retry.call_with_transient_retry(provider_call, *, describe, policy=None,
  sleep=asyncio.sleep, rotate_key=None, on_key_rotation=None) -> Any` — awaits
  `provider_call()`, retrying transient failures up to `policy.max_retries` with cooldowns
  growing exponentially from `base_cooldown_s` to `max_cooldown_s`, jittered to 50–100% so
  concurrent agents desynchronize. Policy defaults from `env.provider_retry_policy()`
  (`config/orchestration.yaml: provider_retry_*`, "Internet stability" section).
  Each wait logs a WARNING carrying `describe`; a non-transient error or an
  exhausted budget re-raises the original exception unchanged. `policy`/`sleep`
  are injectable for deterministic tests.
  `rotate_key(retire_current)` is consulted **first** and only for `is_key_scoped_provider_error`
  failures: it switches to a key this call has not used and returns its label (or `None`
  when exhausted), and the retry that follows spends no cooldown and no retry budget.
  `on_key_rotation(label, exc)` is awaited for the ledger event and never affects control
  flow (a raising hook is swallowed).
- `retry.is_exhausted_key_error(exc, provider) -> bool` — the non-refilling subset of the
  key-scoped class, again per provider. Anthropic: `billing_error`, or a message naming the
  credit balance; its 429 always refills. OpenAI: a `type` of `insufficient_quota` or a `code`
  of `credit_balance_exhausted` / `organization_spend_limit_exceeded` /
  `project_spend_limit_exceeded` / `organization_usage_limit_exceeded` — **all of which arrive
  as 429s**, so "a 429 refills" is true for Anthropic and false for OpenAI. A failure in this
  class also **raises rather than cooling down** once rotation is exhausted: a quota that does
  not refill cannot be waited out, and OpenAI's reads as transient by status alone.
- `keys.KeyPool(provider)` — the keys configured for one provider and which is live.
  Reads `<PROVIDER>_API_KEY` then `<PROVIDER>_API_KEY_FALLBACK`, dropping a fallback that is
  blank or identical to the primary. `.active()` (the key, or `None` so the SDK keeps its own
  resolution rather than being handed an empty string), `.active_label()` (`primary` /
  `fallback1` / `unset` — log-safe, never the value), `.has_fallback()`,
  `.rotate(exclude=…) -> str | None` (skips retired keys), `.retire_active() -> str`
  (takes the live key out of rotation for good — a spent balance only).
- `keys.key_pool(provider)` / `keys.active_key(provider)` — the process-wide pool, built
  lazily so it reads the environment *after* `.env` is loaded. `keys.reset_pools()` drops the
  cache (tests, and the preflight checks) and every refused login with it (`logins.clear_logins`).
- `logins.LOGIN_VARIABLES` — `{"anthropic": "CLAUDE_CODE_OAUTH_TOKEN"}` (Codex's login is a file).
- `logins.official_pairing(provider, harness)` / `logins.official_harness(member) -> bool` — a model
  on its own vendor's official harness (`HARNESS_ENDPOINTS` value `None`); a member naming no harness
  (`auto_research`) is not.
- `logins.Credential(label, billed, env, login_file=None)` — frozen; `label` `login|primary|fallback1`,
  `billed` `subscription|api`, `env` the variables the caller puts in the child (the token, or the
  live key under its variable; `{}` for a Codex login), `login_file` the Codex login a session
  copies; `.login`.
- `logins.resolve_credential(member) -> Credential` — the login when the member runs on its own
  vendor's official harness, the login is present (the variable non-blank; the Codex file exists)
  and not refused; else `key_credential(member)` (the live key through `keys.resolve_key`, labelled
  by the pool's slot). A non-matching pairing never reads a login.
- `logins.refuse_login(provider, *, reason, resets_at=None)` (`unauthorized` | `usage_limit`) /
  `logins.login_blocked(provider)` / `logins.clear_logins()` / `logins.release_login(provider)` — the
  process-wide refusals (`release_login`: one entry, `tests/conftest.py`'s per-run tables).
  `Credential.env` is left out of its repr.
- `logins.codex_login_home()` — `runtime_data_dir()/logins/openai-codex`.
  `seed_codex_home(home)` copies its `auth.json` into a session's `CODEX_HOME` (0600, under the
  lock); `retire_codex_copy(home) -> bool` writes a copy back and removes it; `write_back_codex_login(home) -> bool` replaces the login with a copy whose `last_refresh`
  is newer and which still holds tokens, atomically under an `fcntl` lock beside it;
  `codex_login_stale(path, days)`; `codex_login_refresh_days()`; `refresh_codex_login()`.
- `logins.check_harness_logins()` — preflight `harness_logins` (after `api_key_fallbacks`): for every
  member on its own vendor's official harness, a set-but-blank `CLAUDE_CODE_OAUTH_TOKEN`, an
  `auth.json` that does not parse or holds no `tokens`, and neither login nor key are refused; a stale
  Codex login is refreshed once.
- `keys.make_rotator(provider) -> Callable[[bool], str | None] | None` — a **per-call** rotation
  callback, or `None` when no fallback is configured *or* the provider is outside
  `ROTATING_PROVIDERS`. Offers each key once per call (the set of tried labels is per-call
  state; the live key is process state). Its `retire_current` argument retires the key it is
  leaving, which the caller sets from `retry.is_exhausted_key_error`.
- `keys.ROTATING_PROVIDERS: tuple[str, ...]` — the providers whose adapter actually sends
  `active_key` (Anthropic and OpenAI). Rotating any other would be **worse than doing nothing**:
  the client would keep the key the SDK resolved from the environment while the caller skipped
  its cooldown — a failover that looks like it works and silently does not. Wiring a provider
  takes **three** things, not one: a cited error taxonomy in `retry`, the adapter line, and its
  name here; `check_api_key_fallbacks` reads the same tuple, so a fallback is validated exactly
  where it can be honoured. **Google is absent deliberately**: its troubleshooting guide and its
  error reference disagree on the vocabulary (`RESOURCE_EXHAUSTED` against `quota_exceeded` /
  `rate_limit_exceeded`), neither publishes the response body, and its SDK's `APIError.code` is
  the HTTP status **integer** where OpenAI's `.code` is a **string** error code — so a shared
  field read would misclassify silently. No rule is guessed for it.
- `keys.env_var_names(provider) -> (primary, fallback)` — the env-var pair for a provider.
- `keys.check_api_key_fallbacks()` — preflight check. Passes when no fallback is set (it is
  optional); raises when one is set but blank, identical to the primary, or set without a
  primary — each a fallback that `KeyPool` silently drops, which would leave a human
  believing a run is protected against throttling when rotation has nowhere to go.
- `PROMPT_DUMP_ENV` (`"AUTO_RESEARCH_PROMPT_DUMP"`) / `_dump_prompt(...)` — verbatim prompt
  dump for leak audits: when the variable names a file, every `ModelHandle.call` appends one
  JSON record (role, member, provider/model, the whole normalized conversation, tool
  definitions, `tool_choice`, schema name, attachment counts) after the request is assembled
  and before dispatch — one record per logical call, not per retry. Unset, the cost is one
  `os.environ.get` and the request is byte-identical; dump failures are swallowed. Known
  narrowness (recorded 2026-08-28): the schema is dumped by name only and attachments by
  count, so field descriptions and figure captions are not in the record; the coder author is
  a harness subprocess and is not covered by this chokepoint.
- `ModelGroupHandle(role: str, handles: tuple[ModelHandle, ...])` — resolved
  model group. Method: `member(name: str) -> ModelHandle`.
- `REQUIRED_ROLES` — required role names that must appear in config: `reviewer`,
  `analyst`, `librarian_io`, `coder`, `analyst_colead`, `status_monitor`, `overseer`.
- The default `models.yaml` comes from `auto_research.config_paths.models_yaml()`, resolved per
  call (never a module-level default, which would be evaluated at import and miss an override set
  afterwards), so a process pointed at another configuration resolves its roles from that one.
- `ModelRegistry(config: ModelsConfig)` — loaded registry. Methods:
  `resolve(name: str) -> ModelGroupHandle` (a role or `<role>/<member>`; `KeyError` naming the unknown
  role or member), `problem(name) -> str | None` (why `name` resolves to nothing).
- `split_model(name) -> (role, member | None)`, `model_role(name) -> str` (a `cost.call` line's
  role), `MEMBER_SEPARATOR` (`/`) — row 6a M.
- `load_registry(path: str | Path | None = None) -> ModelRegistry` —
  load and validate a registry from YAML.
- `resolve(name: str, path: str | Path | None = None) ->
  ModelGroupHandle` — convenience resolver of a role or `<role>/<member>`.
- `provider_for(name: ProviderName) -> ModelProvider` — construct a provider
  adapter for a config provider. A provider outside `CHAT_PROVIDERS` gets a
  `HarnessOnlyProvider`: the role still resolves (for stamps, decorrelation and the launch
  checks) and a chat call against it raises stating that its model is driven by an author
  harness.
- `ResponsesProvider.call(...)` — the shared Responses-dialect implementation, subclassed by
  `OpenAIProvider`, `DeepSeekProvider`, `ZaiProvider` and `DashscopeProvider`, each supplying
  only a `vendor` descriptor. It resolves the key through `keys.resolve_key` (the same
  resolution the coder harness uses, so a run never authenticates two of its own actors from
  different keys) and builds the client at the member's `base_url` or the vendor's.
- `AnthropicProvider.call(...)`,
  `GoogleProvider.call(...)` — provider-specific SDK calls returning
  `ModelResponse`. The Anthropic `schema=` path uses `messages.parse(output_format=)`
  (the SDK's `transform_schema` strict-ifies the Pydantic model and the API constrains
  decoding); `tools=` uses `messages.create`.
- `anthropic.tool_entry(tool) -> dict` — the Messages API entry `AnthropicProvider.call` sends for one
  of our tool definitions (name, description, input schema, `strict` when the tool asks for it),
  before its tool-search and cache marks. `anthropic.output_schema(schema) -> dict` — the JSON output
  schema the SDK sends for a Pydantic class (`to_json_output_format`). `anthropic.request_schemas(tools,
  schema) -> (strict input schemas, output schemas)` — one request's schemas as sent, what the limits
  count.
- `schema_limits` — the documented limits on the schemas one request asks a provider to compile:
  `SCHEMA_LIMITS` (provider -> `SchemaLimit(what, cap, count, source)` rows, each from that provider's
  own documentation), `WIRE` (provider -> how its adapter sends one request's schemas),
  `parameters(schema)` (every parameter at any depth: an object's properties, an array item's, an
  `anyOf` branch's, a `$ref` target's at its use, with whether `required`), `is_union`,
  `counts(provider, tools, schema)`, `wire_problems(provider, tools, outputs)`,
  `request_problems(provider, tools, schema) -> list[str]`. Anthropic's rows (structured-outputs page,
  "Schema complexity limits", read 2026-11-30): 20 strict tools, 24 optional parameters and 16
  parameters with union types (`anyOf` or a type array) per request, across its strict tools' and JSON
  output schemas. Counting every depth reproduces Anthropic's own count twice (26 for the two-field
  `author_chain`, LV6; 26 again for a mutated chain probed live). Checked by the quick tier only
  (`tests/test_schema_limits.py`, user ruling 2026-11-30: no launch check). Unverified readings (row SL
  review): an array whose `items` is a union is not counted; a `$def` used N times counts N times (Anthropic may
  count it once); unused `$defs` are not counted; the optional-parameter rule is not calibrated live (every strict
  schema counts 0, all properties required); a strict site the test's `SITES` list names in free text is not
  verified.

## Changelog
Compacted 2026-11-21 (D1), 2026-11-30 and 2026-12-02 (by period); detail in git history.
- 2026-05-26 -> 2026-09-25 — the provider abstraction over six vendors (native OpenAI / Anthropic /
  Google; DeepSeek, Z.AI, Alibaba over the Responses dialect), structured output, function calling,
  native image blocks, usage token classes, Anthropic context editing, the response as the assistant
  turn, key failover (`keys.py`), the harness-only coder providers, transient retries by body,
  `ToolCall.arguments_error`. Rulings: DeepSeek text-only (2026-08-19, retired by Z1h below);
  `max_output_tokens` dropped wherever optional, Anthropic `max_tokens` 21000 (2026-09-02);
  `documents: false` members still raised on documents (2026-09-02, superseded by A2's sanitiser);
  Google parts captured twice and OpenAI `phase` not replayed, recorded not fixed (2026-09-09).
- 2026-10-06 -> 2026-10-18 — receipted files read through `read_receipted` [F26]; context-overflow
  work: context windows per member, the media guard's limits; clearing excludes only `message`,
  `wait_for_reply` and tool search (ruling B11); a conversation only grows at its end within a turn
  (ruling B6).
- 2026-11-03 -> 2026-11-04 — the input validator's media check (user ruling: an image or PDF that does
  not decode is withheld with a note); every exception a model call raises contained by the unit
  (A4); the model-input sanitiser in `ModelHandle.call` (A2, A3); vendor media limits re-read from
  each vendor's docs (Z1–Z1g); model capability is configuration, `config/model_capabilities.yaml`
  (Z1d, user rulings); the paid `member_media` preflight probe (Z1e); DeepSeek V4.1-Flash takes images
  (Z1h, user ruling).
- 2026-11-19 — Phase 3 step 1 B5b (user ruling 2026-11-19): provider server compaction removed on
  every vendor (`anthropic._compaction_edit`, `_responses._compaction_threshold`); a response that
  still carries one is recorded as an anomaly.
- 2026-11-21 — D1: the required roles listed as the registry holds them; `compactor` removed from
  `REQUIRED_ROLES`, and the `compactor` / `session_compactor` roles from `models.yaml` (user ruling
  2026-11-21): compaction is a fork on each seat's own model.
- 2026-11-22 — Phase 3 step 3 (row CF, docs review): `HarnessName` = `auto_research | claude-agent-sdk |
  openai-codex` (ruling: runtimes by package name); `RoleModelConfig.runtime`; `media_probe` and
  `_doc_parse` test the runtime, not `harness is None`; the unit runtime pairing worded.
- 2026-11-30 — **Strict-schema limits** (row SL and its review; main's rulings 2026-11-30): `schema_limits`
  (Anthropic's documented strict-schema limits, counted over what the adapter sends) and `anthropic.tool_entry` /
  `output_schema` / `request_schemas` (one function each, shared by the call and the count), after a live worker's
  first call was refused (LV6: 26 union-typed parameters, limit 16); a `$ref` property counts as its target; the GUARD
  scan also finds `strict=`, `setdefault("strict")`, `output_config` and Gemini's `response_schema`. Residuals:
  OpenAI's per-schema limits are not encoded (two orders of magnitude under, the level count undocumented); DeepSeek,
  Z.AI and DashScope document none; Anthropic's grammar-size limit and 180 s compile timeout have no documented count;
  an SDK runtime's door tools carry no `strict` over MCP (only its fork's output schema counted); a reviewer holder is
  covered by the worst case only; a schema handed on in `**kwargs` is not scanned; a union as an array's `items` and a
  `$def` used twice have no documented count; the optional-parameter count never checked against a live refusal; the
  live probe sent no output schema; `author_chain` holds 14 of 16 union slots.
- 2026-11-30 → 12-01 — `REQUIRED_ROLES` holds `overseer` (main's ruling D1); row 6a M: `ModelRegistry.resolve` takes a
  role or `<role>/<member>` (`problem`, `split_model`, `model_role`; member names unique in a role, no `/` or space),
  residual (main's ruling): the spawn tool's prices come from the meter's source, which differed from `models.yaml`'s
  `priceMTk` for `gpt-5.6-terra` and `gpt-5.6-sol`; row 6a S: one `analyst` model role in `REQUIRED_ROLES`; row 6a D:
  docs name a unit, a child, a holder and the router.
- 2026-12-01 → 12-02 — **Streaming** (row M1, rounds 2–3, its review): every chat adapter but Google's streams,
  returning the same `ModelResponse`; the non-streamed paths and `_REQUEST_TIMEOUT_S` deleted; the silence limit and
  the attempt backstop (`model_silence_timeout_s`, `model_attempt_timeout_s`); mid-stream errors, a stream without its
  terminal event and transport errors classified for `retry.py`; every SDK client closed after its call;
  `anthropic.MAX_TOKENS` and `providers.output_limit` replace the members' `max_tokens`; a member's `stream` /
  `max_tokens` / `max_output_tokens` refused at config load; tests fake only the vendor's HTTP transport
  (`tests/vendor_wire.py`). User rulings (round 2): backstop 900 s, retried at most once; a failed attempt's streamed
  usage booked as a `failed_attempt` `cost.call`; Anthropic `max_retries=0`; replayed Responses items via
  `to_dict(mode="json")`, the top-level null strip dropped. Review: the Anthropic schema rides as
  `output_config.format`, parsed after `message_stop`, so an answer that does not parse is billed whole as a failed
  attempt; residuals: a Responses attempt failing mid-stream books nothing, an Anthropic one cut mid-stream books the
  output counted so far, a call cancelled from outside books nothing, failed attempts count in `llm_calls`. Main's
  rulings (round 3): a backstop cut named as its limit and counted (never refunded, never a passing fault);
  `retry.retry_after_s` honoured as the cooldown, capped; a hosted tool search's null `call_id` replayed absent.
- 2026-12-02 — Row R1 (ruling: the strip kept until a live replay shows it unneeded): `_as_input_item` replays a hosted
  search's null `call_id` as sent, accepted live (gpt-5.6-terra, `logs/dev/c2-probe-20261202/null_call_id/`).
- 2026-12-02 — Row C2 (user rulings 12-01/12-02): `ModelResponse.prompt_tokens` and `prompt_size()`; the Anthropic
  adapter reads the request's size from `message_start` (live: 7,164 = `count_tokens`, final usage 14,752 under tool
  search), the final usage billing only.
- 2026-12-02 — Row U1 (user rulings: billing external, litellm alone): `ModelUsage.vendor` (the vendor's usage
  object, kept by every adapter through `_json.usage_json`, what litellm prices); `_responses_usage` takes OpenAI's
  cache writes out of fresh input (a subset of `input_tokens`) and is the one Responses mapping, shared with Codex
  through `codex_response_usage` and `codex_breakdown_usage`; `RoleModelConfig.priceMTk` deleted.
- 2026-12-02 — Row DS (user: "use DeepSeek V4.1-Flash for all"): `deepseek-v4-pro` no longer a configured model; the DeepSeek adapter's comments state that a document reaches Flash only as a Files API `file_id` (parsed server side), so the local parse stays; live probe `tests/test_live_deepseek_media.py` (image and parsed PDF answered; an inline `input_file` refused 400).
- 2026-12-05 — Row CAP (user ruling: the Anthropic cap is the highest the API allows): `anthropic.MAX_TOKENS` 21000 → 128000, the documented maximum; preflight `anthropic_max_output` reads each member's model maximum from the Models API (lower refused, absent warned); a call the output limit cut is marked `arguments_error = CUT_OFF_ARGUMENTS` by every adapter (last block of a `truncated` response; a Responses item `incomplete`), never run on what arrived (F-1, ledger ar-b6f9d331 seq 504/524/530).
- 2026-12-05 — Row AUTH: `logins.py` (the login before the keys on a model's own vendor's official
  harness: the Claude token, the Codex `auth.json` copy and write-back, refused logins, preflight
  `harness_logins`); `keys.reset_pools` clears refused logins. Measured Codex 0.171: forced ChatGPT
  login refuses a live API-key login, `preferred_auth_method` ignored (probe
  `scratchpad/auth_cap/AUTH/probe_forced.py`, offline). Main's ruling (B): Codex fails over in a new
  app-server on the key.
- 2026-12-05 — Row CAP review fixes (main's rulings): a `refusal` stop runs no call of its response (`REFUSED_TURN_ARGUMENTS` on every call, all three adapters, R1); `model_attempt_timeout_s` 900 → 3600 (R2); `anthropic_max_output` asks only our-harness members, each with its own key, under transient retries within `PROBE_TIMEOUT_S`, a silent API refused (R3); Responses trusts an item's own `status`, the position rule only for an item without one (6a/6b).
- 2026-12-05 — Row AUTH review fixes: an unrelieved login refusal is account-wide (R6); a failed launch refresh warns beside a key, refuses alone (R7, `$CODEX_BIN` stand-in test); the coder blocks the login (R8); `retire_codex_copy`, `release_login`, `Credential.env` out of the repr (#8, #9, #17, #18).
- 2026-12-05 — Row ON: `overseer` described as every run's seat (no switch), called at the first spawn.
- 2026-12-08 — The live context-editing cell retired (the path is off by ruling B12); its mentions here and in `env.py` say so.
- 2026-12-17 — Module small_defects, row 5: `check_member_media` carries the checklist's `not_run_after_failure = "not sent"` marker; a failed earlier check (installer audit: `required_env`) no longer lets its paid requests go out.
- 2026-12-17 — Module test_health, review fixes R1: google-genai 3.6.1's six new `Part` fields and the `MEDIA_PROCESSING` hosted tool type are recorded in the Part census (none is a call or its result); the Google adapter's `_has_unresolved_server_tool` docstring names agentic video's media processing among Gemini's hosted tools.

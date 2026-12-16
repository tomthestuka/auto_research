---
paths:
  - "config/models.yaml"
  - "config/model_capabilities.yaml"
  - "src/auto_research/models/**"
  - "src/auto_research/observability/**"
  - "src/auto_research/preflight.py"
  - "src/auto_research/sandbox/coder/**"
  - "src/auto_research/harness/**"
---
<!-- CLAUDE.md sections moved here 2026-12-16; loaded by Claude Code when an agent touches a file above -->

## 6. Config-driven model registry

All model selection lives in `config/models.yaml`: **role → members**, each a provider, model id and parameters; a role
runs its first member unless one is named. No model id appears in source; a thin provider abstraction backs any role
with any provider (no routing framework).
- **Required roles** (`models/registry.py` `REQUIRED_ROLES`): `reviewer`, `analyst`, `librarian_io`, `coder`,
  `analyst_colead`, `status_monitor`, `overseer` (every run's seat, called at the first spawn; its template loads with every definition).
  **Compaction has no model role:** its fork runs on each unit's own model (§9.12). **No member is named in code**
  (2026-12-01): a seat names its member in its topology (`config/topology.yaml`), a spawn names one or takes its role's
  first.
- **What a model takes is configuration** (ruling 2026-11-04): `config/model_capabilities.yaml`,
  `provider → model → {images, documents}`, from each vendor's model page (citations in `config/DOCS.md`); adapters keep
  only vendor-wide wire behaviour and documented limits. Launch refuses a member without an entry; preflight's last
  check before the human channel's (`member_media`) sends every chat member one tiny image and one tiny PDF. No member carries a capability flag.
- **Providers:** OpenAI, Anthropic, Google, DeepSeek, Z.AI, Alibaba (the last three over the Responses dialect);
  reaching a vendor is not eligibility (the table and a live probe are). **Figures reach the roles sent them**
  (the reviewer and every analyst: a tool's figures in its own turn, a child's placed figures with its delivered report); no member is refused for the media it takes (main's ruling, 6a row M): the sanitiser withholds an image from a text-only member with a note; the co-lead receives no image by construction, the
  librarian needs documents, the status monitor neither; an author is a harness subprocess, never a `ModelHandle`.
  Since `view_receipt` opens any receipt, any role may be handed any medium (ruling 2026-11-04); the sanitiser (§9.3.9)
  makes that safe.
- **DeepSeek's only configured model is `deepseek-flash`** (V4.1-Flash-1017; user, 2026-12-02): it takes images; it
  takes no inline document (DeepSeek parses a document only as a Files API `file_id`, which this adapter does not
  use), so documents go as the local parse. `deepseek-v4-pro` is no configured model (launch refuses a member naming
  it). Qwen Max follows its documented input.
- **Authoring and review:** every configured seat has passed its live tests and counts as reliable until the human
  says otherwise (ruling 2026-11-21, superseding "only Claude and GPT"); **author and co-lead are
  different vendors** (the rule reads the author's actual vendor; [P2
  §9.3](CLAUDE_p2.md#93-actors-and-the-propose--author--review-flow)). The `coder` member
  names a model **and** an SDK runtime; a member's `harness:` names its agent runtime by package, `auto_research` (our
  harness, the default of a member naming none), `claude-agent-sdk` or `openai-codex` (2026-11-22); a unit member's
  (provider, runtime) pairing is checked at launch as the coder's is (a documented endpoint needs `base_url`, its key
  variable set); legal pairings are a table (`sandbox/coder/harness.py`). Architectural choices stay with the holder.
- **Defaults today** (config): reviewer `claude-fable-5` (+ `gpt-5.6-sol`); `analyst` members `claude-sonnet-5` (a
  spawned analyst's default), `gpt-5.6-terra`, `claude-opus-5` (the configured coordinator, `analyst/claude_opus_5`);
  `librarian_io` `claude-sonnet-5`, coder `deepseek-flash` under `openai-codex`, co-lead
  `gpt-5.6-sol`, status monitor `gpt-5.6-luna` (no output cap: Anthropic's required `max_tokens` is the adapter's constant
  `anthropic.MAX_TOKENS` = 128000, the documented maximum (platform.claude.com models overview; preflight
  `anthropic_max_output` refuses a member on our own harness whose model allows less), never a member parameter; a member naming `stream`, `max_tokens` or
  `max_output_tokens` is refused at load), overseer `claude-opus-5` (every run; no seat edits, `--seats overseer=` switches it in a test session; no vendor decorrelation: the key is
  context isolation, user 2026-11-30); embeddings deferred (§12).
- **Logins on official harnesses** (user 2026-12-05, module auth_cap): a model on its own vendor's official harness
  (Anthropic on claude-agent-sdk, OpenAI on openai-codex) signs in with the operator's subscription first
  (`CLAUDE_CODE_OAUTH_TOKEN`; Codex `auth.json` under `<runtime_dir>/logins/openai-codex`, a copy per session written
  back), then the primary and fallback keys; any other pairing keeps keys only; a refused login fails over at the
  door, recorded `auth.failover`, the turn going on (a refusal no key can relieve is a run incident); `session.open`,
  `coder.session_start` and `cost.call` name `credential` and `billed`, `run.metrics` the subscription's share. A
  response cut at the output limit, or stopped as a refusal, runs none of its unfinished or refused calls.
- **Phase 3:** a unit's model is its definition's `model` role; a new definition adds a role entry. The decorrelation
  rule is checked for every unit granted the pipeline (§9.7).
- **A provider-limit 400 earns a collector test** (user 2026-11-30, moved from working memory 2026-12-16): a quick test
  builds every structured output through production's builders and checks the documented limit, guarded by an AST scan
  that every strict or output-schema site is covered (`tests/test_schema_limits.py`).

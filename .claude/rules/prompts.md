---
paths:
  - "prompts/**"
  - "src/auto_research/agents/prompts.py"
---
<!-- CLAUDE.md sections moved here 2026-12-16; loaded by Claude Code when an agent touches a file above -->

## 4. `CLAUDE.md` and `DOCS.md` are build-time only

No runtime model sees `CLAUDE.md` or a `DOCS.md`. Runtime agents are configured only from `prompts/` (one file per
role), task data and schemas; the urge to give a model "context about the project" means the information belongs in
its prompt or task schema. The tool author's structure context comes from toolkit source, `prompts/coder.md` and
config ([P2 §9.3](CLAUDE_p2.md#93-actors-and-the-propose--author--review-flow)).
- **`prompts/conventions.md`** holds what every unit needs (how `turn_end`, receipts, citation and the channel work; the
  manuscript register; run-coined terms said plainly), loaded before each unit role's prompt (2026-10-27,
  `agents.prompts.UNIT_ROLES`); the role file holds its job and scope. Every analyst weighs every incoming text as
  a claim to check against receipts; briefs (a spawn's or a `rebrief`'s task brief, a `tool_request`, a job) name results by handle (2026-10-26).
- **The domain is the toolkit's** (ruling 2026-11-09): prompts name no archive, mission or package; they point to the
  toolkit's root and package `README.md`s, read like any file (a recorded read, never evidence).
- **`prompts/runtime_<package>.md`** is an agent runtime's tool-name note (claude-agent-sdk, openai-codex), loaded
  after `conventions.md` for a unit on that runtime; a test requires one per registered runtime.
- **`prompts/session_compactor.md`** is the compaction fork's instruction ([§9.12](compaction.md#912-context-and-compaction)), read by
  each unit's own model; it is no role's system prompt (`compactor.md` no longer exists).

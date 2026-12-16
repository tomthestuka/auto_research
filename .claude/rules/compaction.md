---
paths:
  - "src/auto_research/harness/**"
  - "src/auto_research/units/runtimes/**"
---
<!-- CLAUDE.md sections moved here 2026-12-16; loaded by Claude Code when an agent touches a file above -->

### 9.12 Context and compaction

User rulings 2026-11-19/20; built step 1 (B5b/B5c, `harness/context.py`; record detail in `harness/DOCS.md`).
- **Context size is the harness's job; billing belongs to an external service** (user ruling 2026-12-02): we own
  the context size only on our own harness (`auto_research`: each adapter's reading, Anthropic's from
  `message_start`, `ModelResponse.prompt_size()`); an SDK runtime's unit reads the size its runtime computes for its
  own compaction (Claude Code's `get_context_usage`, else the request's `message_start`; each Codex response's whole
  input). Dollars come from outside: litellm's cost functions over the vendor's own usage object (our harness, Codex
  units, the Codex coder), Claude Code's own cost for claude-agent-sdk units and the Claude coder; we keep no price
  arithmetic of our own.
  Context size (the prompt of the latest pass) and billed tokens (every pass of a request) are different quantities.
- **One mechanism, ours, for every unit and vendor:** provider server compaction off (Anthropic `compact_*`, OpenAI
  Responses); Anthropic context editing off (B12: each clear rewrote the whole prompt cache). **Every runtime too**
  (ruling 2026-11-22: "our deliberate context editing beats any vendor compaction during persistent runs"): an SDK's
  own compaction is off (Claude `DISABLE_COMPACT`); Codex's, which cannot be, sits above the unit's window
  (`compacts_at`, 90% of the window Codex reports) and is detected if it ever runs (`runtime_compaction`, ours runs at
  once). A session compacts where our loop does, after the caps check while the door holds the request's last result:
  the runtime is interrupted, the record is built by code from the driver's shadow transcript, its sections come from a
  fork of the SDK session (Claude `resume` + `fork_session` with `output_format`; Codex `thread/fork` with a strict
  `outputSchema`; no structured answer is asked once more), and the session restarts seeded `[system, task, record]`
  (built step 3, row CX).
- **It compacts every round, the latest included,** into one user message: `[system…, task, record]`, ending on a user
  turn, so no assistant turn, tool call or thinking block is carried.
- **Information classes**, compacted from the lowest: **C1** execution results → **C2** reasoning → **C3** planning and
  scoping → **C4** request, framing, human words, questions to the unit → **C5** system prompt, conventions, tools. Code
  restates C5 and C4 word for word and masks C1 to stubs (the receipt keeps every byte); C2 and C3 come from the fork.
  C5 + C4 alone over the window raises `ContextTooLarge`, a recorded failure.
- **The fork** is the unit's own model over its unchanged live conversation (cached prefix, thinking valid), its last
  call's tools refused, sections through native structured output (Z.AI, Alibaba: a synthetic emit tool), instruction
  `prompts/session_compactor.md` (after Claude Code's compactor; values only as `{{h#/p}}`; the no-fabrication ban). C2
  is its logical trajectory (insights, justifications, ruled-out paths), never empty, never a replay of plans code
  holds. **Never discarded for its content:** a missing section is asked once more, then `None`; an unknown handle is
  marked in place (the record is navigation; a typed number stays text, row VB N1). Only a fork that raises or twice fails to answer leaves
  a record without its sections.
- **Triggers** (never a little each round; at least one round apart): **forced** at window − min(max output, 20k) − 13k;
  **media pressure**; **cold cache** (idle past `compaction_cache_ttl_s` or a key change, prompt ≥
  `compaction_cold_min_tokens`; stops after three refills in a row); **turn boundary** (task not kept; the fork for a
  turn ≥ the cold floor, code alone below). Forced and media compactions run **mid-link** (the open link's record is a
  fork of that link's conversation; the holder's chain re-anchors); a cold-cache one waits.
- **The record:** head line; **Pinned** (first task, every human ruling word for word, labelled direction, never
  receipts); **Milestones**; **the conversation**, one time-ordered thread of every text with the human and the team,
  the last `compaction_recent_team_messages` (20) team texts word for word, older ones one line each (the human's
  words always whole); **texts shown** (a child's report, a brief, an answer) one line each (sender, status, the
  receipts it cites), their words in files under `reports/shown/`; **coding links**: a closed link one line of code
  facts naming its round (outcome, commit, CI, co-lead; no summary fork, ruling 2026-12-02: "a scientist no longer
  has to care about the code implementation, after it proved itself to work"), an open link as its own fork;
  **where the work stands** and **how you got here** (forward "because …, therefore …", citing tags); **the calls**, an
  index of one line per call (`[tag] tool → receipt`; a `view_receipt` call names the receipt it opened; those the
  fork needs marked "reopen with view_receipt"), the last `compaction_index_entries` (200) kept, older ones folded into
  a count line except those needed or cited; texts shown and closed links fold past `compaction_texts_lines` (50) the
  same way; **paper digests**, one per paper; the **resume line**. **The record's cap** (rulings 2026-12-01/02):
  `compaction_record_cap_tokens` (40k), measured at the unit's own characters per token; over it, the fork is asked
  once for shorter sections, then the index folds further, then the turn ends as a recorded failure ("context
  exhausted"; at a turn boundary, inside the turn that opens), its parent told; no brake on forced compactions.
  **`view_receipt`** of a toolkit result shows its arguments (`$ref`s as written, defaults marked), its result and its
  **full provenance**, newest first, `outputs ← tool ← inputs` (the lineage walk, `view_receipt_provenance_lines`
  30 newest, then the frontier to continue from, then the first `view_receipt_provenance_origins` (30) origins and a
  count), so a folded call a later call used can be rediscovered (one no later call used may be lost, §13). Tags
  `r{seat turn}` (an older ledger's `r{pass}.{round}` read as recorded), `t` call, `L` link, local time, never relative; human words
  sit in Pinned and in the thread (both accepted with the layout, 2026-11-19).
- **Report copies** replace a draft block and a `read_report` tool: after each accepted report write and `turn_end` the
  guard writes a text copy of every report of the turn into the unit's folder for `read_file` (navigation; relaxes the
  2026-09-25 out-of-reach rule for text copies only; the JSONL record stays beside the ledger).
- **Accounting is a seam in the compactor** (each block's class, size, fate, destination at decision time; totals on
  each `…compaction` event, the next call's cache tokens on `…compaction_cache`). `analyst.tool.compactor_failed` appears
  only in old ledgers (no fork summarises a closed link since 2026-12-02).
- **Open (unruled):** the cold floor (20,000) and cache lifetime (300 s, every vendor); per-class caps (none needed).

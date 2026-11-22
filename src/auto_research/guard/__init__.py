"""The MTA guard: the rules that make a harness loop a Minimal Trustable Agent (CLAUDE.md §2b,
§9.3), as hook implementations and tool sets on ``auto_research.harness`` (Phase 3 step 1).

- ``guard.turn`` — one unit turn's exit state (``TurnState``), written by the guard where
  ``turn_end`` is accepted, read by the exit rules with no loop object (step 3, T1);
- ``guard.exit`` — the one exit: same-batch refusal, the terminal nudge, the filing record;
- ``guard.report`` — the report tool set (``write_report``, ``edit_report``, ``turn_end``) and the
  lock;
- ``guard.channel`` — the quick channel and its rules.
- ``guard.inputs`` — the input validator's tool half: a call's context, argument kinds, ``$ref``
  resolution against the unit's own receipts, record pins (B23);
- ``guard.receipts`` — the runtime's receipts at the tool boundary: the in-process and backend
  wrappers, inputs hashing, the store bracket, the commit, paper and page receipts (B23), and the
  call's record on its ledger line (``call_record``);
- ``guard.server`` — the tool server's door: every call into the unit's own tools, for any runtime
  (in-process, the claude-agent-sdk's MCP server, Streamable-HTTP MCP; step 3, TS).

Import from the submodules: this package imports nothing itself, so a submodule loads only what it
needs (``guard.report`` reads ``agents.react``; ``agents`` imports the guard back).
"""

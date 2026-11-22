"""The exit guard: a unit leaves its loop only through an accepted terminal call (CLAUDE.md §2b,
§9.3.1), as hooks on the harness loop (Phase 3 step 1, B1).

- :class:`SameBatchRefusal` — a call placed after an accepted terminal call in the same batch is
  answered, never run (2026-09-25);
- :class:`TerminalRequired` — a loop that must file is told how to whenever it stops calling tools
  (``require_terminal``);
- :class:`Filing` — what the loop's end leaves on the unit: the filed form (``last_filed_form``,
  the turn's ``TurnOutcome.filed_form``), and on an unfiled end whether a draft was written.

Moved here from ``agents/loop_hooks.py``, which re-exports them; the hook shapes are the harness's
(``harness.loop.Hook``), which mirror the external SDKs' seams (plan §2).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from auto_research.harness.loop import Hook, LoopContext, LoopEnd, Proceed, ToolRun
from auto_research.harness.tools import ToolOutcome
from auto_research.models import ModelResponse

#: What a role is told when it stops calling tools without having finished.
#:
#: States the channel rule first, because that is the actual mistake: a turn with no tool call
#: reaches the harness as nothing at all, however much text it carried. Then the three routes
#: out, so the model is told what to DO rather than only what it failed to do. Human wording,
#: 2026-09-15, after a worker lost a completed 14-quantity reproduction to a 58-character turn:
#: **the normal exit is the only allowed exit.**
TERMINAL_REQUIRED_NUDGE = (
    "Your actions and conclusions only reach the harness as tool calls — a turn without one "
    "arrives as nothing, whatever text it carried, and cannot end your turn. To investigate "
    "further, call the tool you need. To record your conclusions, call write_report, and "
    "edit_report to revise what you have written. When your report is complete, end "
    "your turn with turn_end: composing the report and submitting it that way is the only way "
    "your work is concluded, and nothing is written on your behalf if you stop any other way."
)


#: How a call placed after an accepted terminal call in its batch is answered (``SameBatchRefusal``):
#: "``<tool>`` was not run: your turn already ended with an accepted ``<terminal>``, ...".
NOT_RUN = "was not run: your turn already ended with an accepted"


class SameBatchRefusal(Hook):
    """A call placed after an accepted terminal call in the same batch is answered, never run, so
    nothing replaces the report the validator accepted (found 2026-09-25: an ``edit_report`` after
    ``turn_end`` overwrote it)."""

    async def wrap_tool(self, ctx: LoopContext, run: ToolRun, proceed: Proceed) -> ToolOutcome:
        if ctx.terminal_call is not None:
            return ToolOutcome(
                text=(
                    f"{run.call.name} {NOT_RUN} {ctx.terminal_call[0]}, and the report it accepted stands."
                ),
                is_error=True,
            )
        return await proceed(run)


class TerminalRequired(Hook):
    """No escape path (§2b). For a role that writes its artifact inside the loop, the terminal
    call is the submission, so any other ending throws the work away. A refusal or a transient
    still ends the loop: repeating the request cannot fix either."""

    async def on_stop(self, ctx: LoopContext, response: ModelResponse) -> str | None:
        if getattr(response, "stop", None) in ("refusal", "transient"):
            return None
        return TERMINAL_REQUIRED_NUDGE


class Filing(Hook):
    """The filing record at the loop's end: on a filed end, the accepted terminal call becomes the
    unit's ``last_filed_form`` and the turn's ``outcome.filed_form`` (D4); on an unfiled end, the
    end's record says whether a draft was written (``unfiled_draft``), read from the provider's
    report workspace, else from the provider itself (the librarian keeps its draft there)."""

    def __init__(self, role: Any, provider: Any, outcome: Any) -> None:
        self.role = role
        self.provider = provider
        self.outcome = outcome

    async def on_end(self, ctx: LoopContext, end: LoopEnd) -> Mapping[str, Any] | None:
        if end.kind == "filed":
            self.role.last_filed_form = ctx.terminal_call
            if self.outcome is not None:
                self.outcome.filed_form = ctx.terminal_call
            return None
        if end.kind == "unfiled":
            workspace = getattr(self.provider, "report_workspace", None)
            draft = getattr(workspace if workspace is not None else self.provider,
                            "written_report", None)
            return {"unfiled_draft": draft is not None}
        return None


__all__ = ["TERMINAL_REQUIRED_NUDGE", "Filing", "SameBatchRefusal", "TerminalRequired"]

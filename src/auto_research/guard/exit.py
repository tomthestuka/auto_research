"""The exit guard: a unit leaves its loop only through an accepted terminal call (CLAUDE.md §2b,
§9.3.1). The rules read the guard's own record of the turn (``guard.turn.TurnState``), never a loop
object (Phase 3 step 3, T1), so the tool server's door and the driver call them as they are:

- :func:`refusal` — a call after an accepted terminal call, or in a turn the driver closed, is
  answered, never run (2026-09-25; step 3 DR2);
- :func:`stop_answer` — what a unit that stops calling tools is told while nothing is accepted.

The hooks adapt them to the ``auto_research`` loop (Phase 3 step 1, B1; ``harness.loop.Hook``):

- :class:`SameBatchRefusal` — :func:`refusal` on each call, and a non-terminal call counted in
  flight;
- :class:`TerminalRequired` — :func:`stop_answer` at each stop (``require_terminal``);
- :class:`Filing` — what the loop's end leaves on the unit: the filed form (``last_filed_form``,
  the turn's ``TurnOutcome.filed_form``), on an unfiled end whether a draft was written, and on a
  failed end whether the guard had accepted the turn's terminal call (``guard_accepted``).

Importing this module loads ``harness.loop`` (the hook base) and ``auto_research.models``; the two
rules need neither. Moved here from ``agents/loop_hooks.py``, which re-exports the hooks.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from auto_research.guard.turn import TurnState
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


#: How a call placed after an accepted terminal call is answered (:func:`refusal`):
#: "``<tool>`` was not run: your turn already ended with an accepted ``<terminal>``, ...".
NOT_RUN = "was not run: your turn already ended with an accepted"

#: How a call in a turn the driver closed is answered (:func:`refusal`): "``<tool>`` was not run:
#: your turn has ended." Nothing the turn does after its end is decided can change it.
CLOSED = "was not run: your turn has ended"


def refusal(turn: TurnState, name: str) -> ToolOutcome | None:
    """The answer to a call of ``name`` once ``turn`` holds an accepted terminal call or is closed
    by its driver (``TurnState.close``), or ``None`` while neither. Nothing runs after an accepted
    ``turn_end``, so nothing replaces the report the validator accepted (found 2026-09-25: an
    ``edit_report`` after ``turn_end`` overwrote it); nothing runs in a closed turn, so no
    ``turn_end`` is accepted after the driver decided the turn's end (an exhausted budget, a
    failure)."""
    if turn.accepted is None:
        if turn.closed is None:
            return None
        return ToolOutcome(text=f"{name} {CLOSED}.", is_error=True)
    return ToolOutcome(
        text=f"{name} {NOT_RUN} {turn.accepted[0]}, and the report it accepted stands.",
        is_error=True,
    )


def stop_answer(turn: TurnState, stop: str | None) -> str | None:
    """What a unit that must file is told when it stops calling tools (§2b: no escape path): the
    terminal nudge while ``turn`` holds no accepted terminal call; ``None`` once one is accepted,
    and for a ``refusal`` or ``transient`` stop (repeating the request cannot fix either)."""
    if turn.accepted is not None or stop in ("refusal", "transient"):
        return None
    return TERMINAL_REQUIRED_NUDGE


class SameBatchRefusal(Hook):
    """:func:`refusal` on each call of the loop: a call placed after an accepted terminal call in
    the same batch is answered, never run. A non-terminal call that runs is counted in
    ``turn.in_flight``; a terminal call is not, so the count it would wait on excludes itself."""

    def __init__(self, turn: TurnState) -> None:
        self.turn = turn

    async def wrap_tool(self, ctx: LoopContext, run: ToolRun, proceed: Proceed) -> ToolOutcome:
        refused = refusal(self.turn, run.call.name)
        if refused is not None:
            return refused
        if run.tool is not None and run.tool.terminal:
            return await proceed(run)
        with self.turn.running():
            return await proceed(run)


class TerminalRequired(Hook):
    """:func:`stop_answer` at each stop of the loop. For a role that writes its artifact inside the
    loop, the terminal call is the submission, so any other ending throws the work away."""

    def __init__(self, turn: TurnState) -> None:
        self.turn = turn

    async def on_stop(self, ctx: LoopContext, response: ModelResponse) -> str | None:
        return stop_answer(self.turn, getattr(response, "stop", None))


class Filing(Hook):
    """The filing record at the loop's end: on a filed end, the terminal call ``turn`` accepted
    becomes the unit's ``last_filed_form`` and the turn's ``outcome.filed_form`` (D4); on an unfiled
    end, the end's record says whether a draft was written (``unfiled_draft``), read from the
    provider's report workspace, else from the provider itself (the librarian keeps its draft
    there). On a failed end after the guard accepted the turn's terminal call, the end's record
    says so (``guard_accepted``): the harness's own fault record reads the loop's view, which a
    fault raised on the way out of the accepted call never reaches. A filed end with nothing
    accepted in ``turn`` is a wiring fault (the loop's terminal tool records into another state),
    raised as ``RuntimeError``."""

    def __init__(self, role: Any, provider: Any, outcome: Any, turn: TurnState) -> None:
        self.role = role
        self.provider = provider
        self.outcome = outcome
        self.turn = turn

    async def on_end(self, ctx: LoopContext, end: LoopEnd) -> Mapping[str, Any] | None:
        if end.kind == "filed":
            form = self.turn.accepted
            if form is None:
                raise RuntimeError(
                    "the loop ended filed with no terminal call accepted in its TurnState: its "
                    "report tools record into another turn's state (guard.turn)"
                )
            self.role.last_filed_form = form
            if self.outcome is not None:
                self.outcome.filed_form = form
            return None
        if end.kind == "unfiled":
            workspace = (getattr(self.provider, "answer_workspace", None)  # a job's answer (RC2)
                         or getattr(self.provider, "report_workspace", None))
            draft = getattr(workspace if workspace is not None else self.provider,
                            "written_report", None)
            return {"unfiled_draft": draft is not None}
        if end.kind == "failed" and self.turn.accepted is not None:
            return {"guard_accepted": True}
        return None


__all__ = [
    "CLOSED", "NOT_RUN", "TERMINAL_REQUIRED_NUDGE", "Filing", "SameBatchRefusal", "TerminalRequired", "refusal",
    "stop_answer",
]

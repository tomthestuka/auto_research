"""A filed brief for a test double (CLAUDE.md §9.8): what a unit's turn hands on beside its report
(``Unit.filed_briefs``), built as production's record rebuilds one (``units.unit.briefs_from_record``)."""

from __future__ import annotations

from typing import Any


def filed(brief_id: str, value: Any, *, locked: bool = True) -> dict[str, Any]:
    """``{brief_id: BriefReport}`` as a filed turn holds it: ``value`` is the brief's model, or the
    text of a one-field brief (``what_to_probe``, ``follow_up``); ``locked=False``: as the turn holds
    it before its ``turn_end`` (what the turn's validators read)."""
    from auto_research.agents.react import brief_type
    from auto_research.units.unit import brief_record, briefs_from_record

    model = brief_type(brief_id).model
    if isinstance(value, str):
        value = model(**{brief_id: value})
    from auto_research.agents.react import BriefReport

    briefs = briefs_from_record(brief_record({brief_id: BriefReport(id=brief_id, value=value)}))
    if not locked:
        briefs[brief_id].locked_by = None
    return briefs


def handle_problems(briefs: dict[str, Any], viewable: Any) -> list[str]:
    """The briefs' own check (``agents.react.brief_problems``: the handles each names), as a filed
    turn's ``turn_end`` ran it before the lock, for a check re-run after the turn."""
    from auto_research.agents.react import brief_problems

    return [f"brief {brief_id}: {p}" for brief_id, brief in briefs.items() for p in brief_problems(brief, viewable)]

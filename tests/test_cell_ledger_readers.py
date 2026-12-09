"""Quick twins of the live cells' own ledger readers (module live_close): what a cell computes from production's
records, pinned on a hand-written ledger, so a live cell's verdict cannot drift unseen."""

from __future__ import annotations


def _row(event: str, at: int, **data) -> dict:
    return {"event": event, "actor": data.pop("actor", "analyst_lead"),
            "created_at": f"2026-12-08T10:{at // 60:02d}:{at % 60:02d}+00:00", "data": data}


def _turn(at: int, *tools: str) -> dict:
    return _row("analyst.brief.tools", at, calls=[{"name": t, "is_error": False} for t in tools])


def test_the_coder_wait_pacing_counts_only_channel_and_wait_turns():
    """main's ruling 2026-12-08: a coordinator's turn that only talks or waits (``message``, ``wait_for_reply``,
    ``list_peers``, ``view_receipt``, ``ask``) is pacing; a turn that runs its REPL, shell or a toolkit tool is
    work (row E1: the coordinator executes), so it does not count toward the busy-loop ceiling."""
    from tests.test_live_coder_wait import _lead_pacing

    ledger = [
        _row("coder.session_start", 0, actor="coder"),
        _turn(10, "wait_for_reply"),
        _turn(20, "message", "wait_for_reply"),
        _turn(30, "mcp_builtin_bash_exec"),
        _turn(40, "research_toolkit_catalog_utils_data_catalog", "message"),
        _turn(50, "list_peers"),
        _row("coder.turn_end", 60, actor="coder"),
    ]
    pacing = _lead_pacing(ledger)
    assert pacing["lead_turns_in_window"] == 3, pacing
    assert pacing["lead_work_turns_in_window"] == 2, pacing

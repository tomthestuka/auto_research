"""Module ui_harness row H2 (``tmp_plan_module_ui_harness.md``): the run view reads an agent's harness from the line
that opened it, and a coding link's from its coder's session start.

Ledgers are written by production's monitor (``tests/test_ui_server_launch_nav.py``'s ``_write``, lines of the
shape row H1 records) and by production's pipeline (``tests/test_ui_server_links.py``'s ``_chain``), folded by
production's fold (``ui.server.fold.RunView``). Quick."""

from __future__ import annotations

import pytest

from tests.test_ui_server_launch_nav import _fold, _ledger, _write

H2 = pytest.mark.xfail(strict=True, reason="row H2 of ui_harness: the fold reads the harness from unit.spawn and "
                                           "coder.session_start")


def _units(rows) -> dict:
    view, _ = _fold(rows)
    return {e.data.instance: e.data for e in view.snapshot() if e.type == "unit"}


def _spawn(name: str, **extra) -> tuple[str, str, dict]:
    return ("unit.spawn", name, {"instance": name, "definition": "analyst", "parent": None, "call": None, **extra})


@H2
def test_h2_an_agents_harness_reads_from_its_spawn_line_before_any_turn(tmp_path, monkeypatch):
    """An agent opened and not yet started (no turn start, no session) reads the harness its spawn line names."""
    rows = _write(_ledger(tmp_path, monkeypatch), [_spawn("a", runtime="claude-agent-sdk")])
    assert _units(rows)["a"].runtime == "claude-agent-sdk"


@H2
def test_h2_a_resumed_agent_whose_old_turn_start_named_none_reads_the_harness_of_its_reopen(tmp_path, monkeypatch):
    """The step-7 case: a turn start that names no runtime (written before row R1 of ui_launch_nav), the run
    stopped, and the resume's reopen naming the harness; the turn goes on with no new turn start."""
    rows = _write(_ledger(tmp_path, monkeypatch), [
        _spawn("a"),
        ("unit.turn.start", "a", {"turn": "a#1", "key": None, "action": "brief", "model": "claude-opus-5"}),
        ("unit.end", "a", {"instance": "a", "reason": "the run was stopped"}),
        _spawn("a", runtime="openai-codex"),
    ])
    unit = _units(rows)["a"]
    assert (unit.model_id, unit.runtime) == ("claude-opus-5", "openai-codex")


def test_h2_guard_a_run_that_named_no_harness_reads_none_and_a_session_refines_the_spawn_line(tmp_path, monkeypatch):
    """Guard (passes on today's code and must keep passing): an old run names no harness anywhere and reads None,
    never a guess; a later ``session.open`` naming another runtime than the spawn line is what the view shows."""
    rows = _write(_ledger(tmp_path, monkeypatch), [
        _spawn("old"),
        _spawn("b", runtime="auto_research"),
        ("unit.turn.start", "b", {"turn": "b#1", "key": None, "action": "brief", "model": "gpt-5.6-sol"}),
        ("session.open", "b", {"turn": "b#1", "runtime": "openai-codex", "session_id": "s1"}),
    ])
    units = _units(rows)
    assert (units["old"].runtime, units["b"].runtime) == (None, "openai-codex")


@H2
def test_h2_a_links_harness_reads_from_its_coders_session_start_and_is_none_when_unnamed(tmp_path, monkeypatch):
    from tests.test_ui_server_links import TAGS, _links, _open_lines
    from tests.test_ui_server_links import _fold as _fold_links

    named = [*_open_lines()[:-1], ("coder.session_start", "coder", {**TAGS, "tool": "t", "runtime": "openai-codex"})]
    (link,) = _links(_fold_links(_write(_ledger(tmp_path / "named", monkeypatch), named)))
    assert link.runtime == "openai-codex"
    (link,) = _links(_fold_links(_write(_ledger(tmp_path / "unnamed", monkeypatch), _open_lines())))
    assert link.runtime is None


@pytest.mark.xfail(strict=True, reason="rows H1 and H2 of ui_harness: production records the coder's harness and "
                                       "the fold reads it")
def test_h1_h2_a_production_links_harness_is_its_coders_pipeline(tmp_path):
    """The approved chain production runs (the drivers' coder member on ``claude-agent-sdk``), folded: the link
    names that harness, and its co-lead unit the one it runs on."""
    from tests.test_ui_server_links import _chain, _links
    from tests.test_ui_server_links import _fold as _fold_links

    chain, rows = _chain(tmp_path)
    events = _fold_links(rows)
    (link,) = _links(events)
    assert link.runtime == "claude-agent-sdk"
    (colead,) = [e.data for e in events if e.type == "unit" and e.data.kind == "colead"]
    assert colead.runtime == "auto_research"

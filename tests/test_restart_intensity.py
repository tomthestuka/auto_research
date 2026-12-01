"""A parent's restart intensity (row 6a A; user ruling 4, 2026-11-30; ``units.run``, ``units.spawn``).

Quick: the window over a parent's child turns as the ledger holds them (``units.run.child_turns``,
``Run.restart_refusal``): the boundary, the window sliding, a brief no turn ran, a line from before the
``turn`` field; the configuration and its preflight check; spend per subtree summing to the run's total.

Slow: production's ``run_research`` on the spawn tests' scripted run (``tests/test_spawn.py``): a starting
unit whose third child failed is refused its next spawn, told what to do, and the human is told through
the run's notify once; a resume keeps the count and tells nobody twice; a nested parent's window slides,
and its own parent is woken by an alert; a run incident and a brief no turn ran are not counted.
"""

from __future__ import annotations

import asyncio

import pytest

# ── quick ─────────────────────────────────────────────────────────────────────────────────────────


def _report(parent: str, child: str, key: str, *, seq: int, filed: bool | None = None, turn: str | None = None):
    data = {"instance": child, "parent": parent, "key": key}
    if filed is not None:
        data["filed"] = filed
    if turn is not None:
        data["turn"] = turn
    return {"event": "spawn.report", "sequence": seq, "actor": child, "data": data}


def _run(**caps):
    from auto_research.units import Run, RunScope

    return Run(max_agents=20, max_depth=5, scope=RunScope(read=frozenset(), write=frozenset(), network=True,
                                                          environments=frozenset()), **caps)


def _outcomes(pattern: str, parent: str = "p") -> list[dict]:
    """``F`` a failed turn, ``S`` a filed one, ``N`` a brief no turn ran, one child each."""
    turn = {"F": "failed", "S": "filed", "N": "not_run"}
    return [_report(parent, f"c{i}", "brief/1", seq=i + 1, filed=ch == "S", turn=turn[ch])
            for i, ch in enumerate(pattern)]


@pytest.mark.parametrize(("pattern", "refused"), [
    ("FF", False), ("FFS", False), ("FFF", True), ("SFSFF", True),
    # The window slides: three failures, the oldest outside the last five.
    ("FSSSFF", False), ("FSSSFFF", True),
    # A brief no turn ran is outside the window.
    ("FFNNN", False), ("FFNNNF", True),
])
def test_the_window_counts_failures_among_a_parents_last_child_turns(pattern, refused):
    from auto_research.units.run import child_turns

    run = _run()
    turns = child_turns(list(reversed(_outcomes(pattern))))  # read in ledger sequence, whatever the row order
    failed = run.restart_refusal(turns.get("p", []))
    assert (failed is not None) is refused
    if refused:
        assert len(failed) == 3 and all(t.failed for t in failed)


def test_each_parent_has_its_own_window_and_an_older_line_reads_from_filed():
    from auto_research.units.run import child_turns

    rows = [_report("p", "a", "brief/1", seq=1, filed=False), _report("q", "b", "brief/1", seq=2, filed=False),
            _report("p", "a", "brief/2", seq=3, filed=True), _report("p", "c", "brief/1", seq=4, filed=False)]
    turns = child_turns(rows)
    assert [(t.label(), t.failed) for t in turns["p"]] == [("a brief/1", True), ("a brief/2", False),
                                                           ("c brief/1", True)]
    assert [t.label() for t in turns["q"]] == ["b brief/1"]
    run = _run(restart_failures=2, restart_window=3)
    assert [t.label() for t in run.restart_refusal(turns["p"])] == ["a brief/1", "c brief/1"]
    assert run.restart_refusal(turns["q"]) is None


@pytest.mark.parametrize(("action", "kept"), [("resume", 2), ("drive_authoring", 2), ("brief", 0), ("review", 0),
                                              ("job", 0)])
def test_a_fresh_turn_of_the_parent_starts_its_window_afresh_and_a_message_resume_does_not(action, kept):
    """Main's ruling D1: the window counts the child turns since the parent's current piece of work began."""
    from auto_research.units.run import child_turns

    rows = [*_outcomes("FF"),
            {"event": "unit.turn.start", "sequence": 3, "actor": "p", "data": {"action": action}},
            {"event": "unit.turn.start", "sequence": 4, "actor": "other", "data": {"action": "brief"}}]
    assert len(child_turns(rows).get("p", [])) == kept


def test_the_configuration_reads_and_preflight_checks_it(monkeypatch):
    from auto_research import env as app_env
    from auto_research.preflight import build_default_preflight
    from auto_research.units.run import Run, check_restart_intensity, restart_intensity

    assert "restart_intensity" in build_default_preflight().names()
    assert restart_intensity({}) == (3, 5)
    assert restart_intensity({"restart_intensity": {"failures": 2, "window": 4}}) == (2, 4)
    for bad in ({"failures": 6, "window": 5}, {"failures": 0, "window": 5}, {"failures": 3, "windw": 5},
                {"failures": True, "window": 5}, [3, 5]):
        with pytest.raises(ValueError, match="restart_intensity"):
            restart_intensity({"restart_intensity": bad})
    configured = app_env._orch_config()
    run = Run.from_config({**configured, "restart_intensity": {"failures": 2, "window": 4}})
    assert (run.restart_failures, run.restart_window) == (2, 4)
    assert (Run.from_config(configured).restart_failures, Run.from_config(configured).restart_window) == (3, 5)
    monkeypatch.setattr(app_env, "_orch_config", lambda: {"restart_intensity": {"failures": 9, "window": 2}})
    with pytest.raises(ValueError, match="at most window"):
        check_restart_intensity()
    monkeypatch.setattr(app_env, "_orch_config", lambda: {"restart_intensity": {"failures": 2, "window": 4}})
    check_restart_intensity()


def test_the_roots_subtrees_and_the_spend_outside_every_unit_sum_to_the_runs_total(tmp_path):
    """Spend per subtree (row 6a A): each root's subtree holds its descendants at every depth, and the
    roots' subtrees plus the spend outside every unit are the run's total, in ``/status`` too."""
    from auto_research.hitl.commands import CommandContext, dispatch_command
    from auto_research.monitor.metrics import ledger_metrics
    from auto_research.run_control import RunControl
    from tests.test_run_metrics import _write_ledger

    ledger = tmp_path / "monitor.jsonl"
    _write_ledger(ledger)  # reviewer → reviewer/c1 → reviewer/c1/c2, and one call outside every turn
    metrics = ledger_metrics(ledger)

    assert metrics["roots"] == {"reviewer": 12 + 124 + 15}
    outside = sum(e["cost_usd"] for e in metrics["unattributed"].values())
    assert sum(metrics["roots"].values()) + outside == metrics["cost_usd"] == 158
    table = metrics["instances"]
    for name, entry in table.items():  # each subtree is the instance plus its children's subtrees
        children = [c for c, e in table.items() if e["parent"] == name]
        assert entry["subtree_cost_usd"] == entry["cost_usd"] + sum(table[c]["subtree_cost_usd"] for c in children)

    async def answer(question: str) -> str:
        return "ok"

    reply = asyncio.run(dispatch_command("/status", CommandContext(
        run_control=RunControl(), roster=lambda: [], monitor_jsonl_path=ledger, status_answer=answer)))
    assert "subtrees   reviewer $151.0000 · outside any unit $7.0000" in reply


def test_refused_rebriefs_are_counted_by_rule():
    from auto_research.monitor.metrics import render_metrics, run_metrics

    rows = [{"event": "rebrief.refused", "sequence": i, "actor": "p", "data": {"rule": rule}}
            for i, rule in enumerate(["unpaired", "restart_intensity", "restart_intensity"], 1)]
    metrics = run_metrics(rows)
    assert metrics["rebriefs"] == {"refused": {"restart_intensity": 2, "unpaired": 1}}
    assert "  rebriefs   refused restart_intensity 2, unpaired 1" in render_metrics(metrics)


# ── slow: production's run_research ──────────────────────────────────────────────────────────────


class _Human:
    """The human channel: takes the run's commands, ends the run when asked, and keeps every notice."""

    def __init__(self) -> None:
        self.context = None
        self.notices: list[str] = []

    async def __call__(self, query):
        from auto_research.schemas.hitl import HumanResponse

        return HumanResponse(query_id=query.id, answer="done")

    def attach_commands(self, context) -> None:
        self.context = context

    async def notify(self, text: str) -> None:
        self.notices.append(text)

    def restart(self) -> list[str]:
        return [n for n in self.notices if "child turns ended without a report" in n]


def _children(scripts: dict):
    from tests.test_spawn_resume import _children as by_brief

    return by_brief(scripts)


def _filed():
    from tests.invariants.drivers import CLAIM, report_content

    return [("write_report", {"content": report_content("worker", claim=CLAIM)}), ("turn_end", {"summary": "filed"})]


def _spawn(name: str, definition: str = "analyst", **extra):
    return ("spawn", {"definition": definition, "name": name, "brief": f"brief-{name}: count the rows.", **extra})


def _seen(answers: list, item):
    def call(sent):
        answers.append(sent.results_text())
        return item
    return call


def _refusals(rows, event="spawn.refused"):
    return [r["data"] for r in rows if r["event"] == event and r["data"].get("rule") == "restart_intensity"]


@pytest.mark.slow
def test_a_starting_unit_past_its_restart_intensity_is_refused_the_human_told_once_and_a_resume_keeps_it(
        tmp_path, monkeypatch):
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError
    from tests.invariants.drivers import CLAIM
    from tests.invariants.test_drivers import _bad_request
    from tests.test_spawn import _human_report, _ledger, _research_run
    from tests.test_spawn_resume import _fresh_nets, _launch

    # The repository's intensity (the drivers' default configuration lifts it for their scripted runs).
    reviewer_net, child_net, _product, run_id = _research_run(
        tmp_path, monkeypatch, config={"restart_intensity": {"failures": 3, "window": 5}})
    human = _Human()
    answers: list[str] = []

    async def stop(sent):
        answers.append(sent.results_text())
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    wait = ("wait_for_reply", {"timeout_s": 120})
    reviewer_net.load([_spawn("alpha"), wait, _spawn("bravo"), wait,
                       # Two failures of five: the third child is started.
                       _spawn("charlie"), wait, _spawn("delta"), stop])
    child_net.load([_children({n: [_bad_request()] for n in ("alpha", "bravo", "charlie")})] * 3)
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=False), timeout=300))

    rows = _ledger(tmp_path)
    assert [r["data"]["instance"] for r in rows if r["event"] == "spawn.task"] == ["alpha", "bravo", "charlie"]
    assert [(r["data"]["instance"], r["data"]["turn"]) for r in rows if r["event"] == "spawn.report"] == [
        ("alpha", "failed"), ("bravo", "failed"), ("charlie", "failed")]
    listed = "alpha brief/1, bravo brief/1, charlie brief/1"
    assert ("spawn was refused: restart_intensity: 3 of your last 5 child turns ended without a report "
            f"({listed}). Work with what you have: file your report, saying what your children could not do, "
            'or ask the human how to go on with message(to="human").') in answers[-1]
    (refused,) = _refusals(rows)
    assert refused["told"] == "human" and refused["delivered"] is True
    assert refused["notice"] == "restart/reviewer/charlie/brief/1"
    assert human.restart() == [
        f"reviewer's spawn was refused because 3 of its last 5 child turns ended without a report ({listed}). "
        "reviewer was told to file what it has or ask you; /steer reviewer <text> gives it direction, and your reply "
        "to its report starts its count afresh."]

    # The resume: the count is the ledger's, and the human was told already.
    reviewer_net, child_net = _fresh_nets(monkeypatch)
    human = _Human()
    answers.clear()
    reviewer_net.load([_spawn("echo"), _seen(answers, ("write_report", {"content": _human_report(CLAIM)})),
                       ("turn_end", {"summary": "filed"})])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=True), timeout=300))
    assert result.verdict.title and not reviewer_net.errors and not child_net.sent
    assert "spawn was refused: restart_intensity: 3 of your last 5" in answers[-1]
    later = _refusals(_ledger(tmp_path))
    assert len(later) == 2 and later[1]["delivered"] == "earlier" and human.restart() == []


@pytest.mark.slow
def test_a_nested_parents_window_slides_and_its_idle_parent_is_woken_by_an_alert(tmp_path, monkeypatch):
    """Two failures of the last three (``restart_intensity: {failures: 2, window: 3}``): the coordinator's
    children go F S S F, the oldest failure slides out, so a fifth child starts; its failure refuses the
    sixth spawn. The coordinator's parent ``mid`` filed and sits idle; the alert alone wakes it (the
    coordinator then holds, filing nothing), and it reads the notice."""
    from tests.invariants.drivers import CLAIM
    from tests.invariants.test_drivers import _bad_request
    from tests.test_spawn import _human_report, _ledger, _research_run
    from tests.test_spawn_resume import _launch

    reviewer_net, child_net, _product, run_id = _research_run(
        tmp_path, monkeypatch, config={"restart_intensity": {"failures": 2, "window": 3}})
    coord, mid = "coord", "mid"
    answers: list[str] = []
    woken: list[str] = []

    async def hold(sent):
        if "brief-sleeper" not in sent.user_text():
            answers.append(sent.results_text())
        await asyncio.Event().wait()

    def mid_resumed(sent):
        text = sent.user_text()
        if "[Notice]" in text and not woken:
            woken.append(text)
            return ("message", {"to": "reviewer", "text": "mid-was-alerted"})
        return ("turn_end", {"summary": "noted"})

    wait = ("wait_for_reply", {"timeout_s": 120})
    filed_review = [("write_report", {"content": _human_report(CLAIM)}), ("turn_end", {"summary": "filed"})]
    # The reviewer keeps a child working (``sleeper`` holds its model call), so its wait_for_reply waits
    # for mid's message rather than finding nothing outstanding.
    scripts = {"sleeper": [hold],
               mid: [_spawn(coord, "reviewer", grant={"spawn": ["analyst"]}), *filed_review,
                     mid_resumed, mid_resumed],
               coord: [_spawn("w1"), wait, _spawn("w2"), wait, _spawn("w3"), wait, _spawn("w4"), wait,
                       _spawn("w5"), wait, _spawn("w6"), hold],
               "w1": [_bad_request()], "w2": _filed(), "w3": _filed(), "w4": [_bad_request()],
               "w5": [_bad_request()]}
    child_net.load([_children(scripts)] * 40)
    shown: list[str] = []

    def reviewer(sent):
        if "mid-was-alerted" not in sent.user_text():
            return wait
        if not shown:
            shown.append(sent.user_text())
            return ("write_report", {"content": _human_report(CLAIM)})
        return ("turn_end", {"summary": "filed"})

    reviewer_net.load([_spawn("sleeper"), _spawn(mid, "reviewer", grant={"spawn": ["reviewer", "analyst"]}),
                       *[reviewer] * 12])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Human(), resume=False),
                                          timeout=240))

    assert result.verdict.title and not reviewer_net.errors and not child_net.errors
    assert not any(v for k, v in scripts.items() if k != mid), scripts
    rows = _ledger(tmp_path)
    assert [r["data"]["instance"] for r in rows if r["event"] == "spawn.task"] == [
        "sleeper", mid, coord, "w1", "w2", "w3", "w4", "w5"], "w5 started: w1's failure had slid out of the last three"
    listed = "w4 brief/1, w5 brief/1"
    assert ("spawn was refused: restart_intensity: 2 of your last 3 child turns ended without a report "
            f"({listed}). Work with what you have: file your report, saying what your children could not do, "
            f'or ask your parent {mid} how to go on with message(to="{mid}").') in answers[-1]
    (refused,) = _refusals(rows)
    assert (refused["parent"], refused["told"], refused["delivered"]) == (coord, mid, True)
    (put,) = [r["data"] for r in rows if r["event"] == "inbox.put" and r["data"]["msg_id"] == refused["notice"]]
    assert put["to"] == mid and put["kind"] == "alert"
    assert (f"[Notice] {coord}'s spawn was refused because 2 of its last 3 child turns ended without a report "
            f"({listed}). {coord} was told to file what it has or ask you. message(to=\"{coord}\") gives it "
            "direction; its report reaches you when it files, and a new brief from you then (rebrief) starts its "
            "count afresh.") in woken[0]
    # mid had filed and was idle: the alert woke it (a resume of its kept turn), nothing else did.
    assert [r["data"]["action"] for r in rows if r["actor"] == mid and r["event"] == "unit.turn.start"][-1] == "resume"
    assert not [r for r in rows if r["event"] == "spawn.report" and r["data"]["instance"] == coord]


@pytest.mark.slow
def test_a_run_incident_in_a_childs_turn_is_not_counted(tmp_path, monkeypatch):
    """A child's account-wide failure (a 401) is the run's incident: the run stops and writes no
    ``spawn.report``; after the resume the child files and, with one failure enough to refuse, its parent
    still spawns."""
    from tests.invariants.drivers import CLAIM
    from tests.test_spawn import _human_report, _ledger, _research_run
    from tests.test_spawn_resume import _fresh_nets, _launch

    class Unauthorized(Exception):
        status_code = 401

    config = {"restart_intensity": {"failures": 1, "window": 5}}
    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch, config=config)

    async def hold(sent):
        await asyncio.Event().wait()

    reviewer_net.load([_spawn("alpha"), hold])
    child_net.load([Unauthorized("invalid x-api-key")])
    with pytest.raises(BaseException):  # noqa: B017, PT011 — the run's incident ends the launch
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Human(), resume=False), timeout=300))
    first = _ledger(tmp_path)
    assert not [r for r in first if r["event"] == "spawn.report"]

    reviewer_net, child_net = _fresh_nets(monkeypatch)
    wait = ("wait_for_reply", {"timeout_s": 120})
    reviewer_net.load([wait, _spawn("bravo"), wait, ("write_report", {"content": _human_report(CLAIM)}),
                       ("turn_end", {"summary": "filed"})])
    child_net.load([_children({"alpha": _filed(), "bravo": _filed()})] * 4)
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Human(), resume=True),
                                          timeout=300))
    assert result.verdict.title and not reviewer_net.errors and not child_net.script
    rows = _ledger(tmp_path)
    assert not _refusals(rows)
    assert [(r["data"]["instance"], r["data"]["turn"]) for r in rows if r["event"] == "spawn.report"] == [
        ("alpha", "filed"), ("bravo", "filed")]


@pytest.mark.slow
def test_a_brief_no_turn_ran_is_not_counted(tmp_path, monkeypatch):
    """A child the run opened but never briefed (a kill between its ``unit.spawn`` and its brief) is told
    to its parent as failed at the resume, ``turn`` ``not_run``: the run's doing, outside the window, so
    with one failure enough to refuse the parent still spawns."""
    from tests.invariants.drivers import CLAIM
    from tests.test_spawn import _human_report, _ledger, _research_run
    from tests.test_spawn_resume import _cut_ledger, _fresh_nets, _launch

    config = {"restart_intensity": {"failures": 1, "window": 5}}
    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch, config=config)
    wait = ("wait_for_reply", {"timeout_s": 120})
    reviewer_net.load([_spawn("alpha"), wait, _spawn("bravo"), wait,
                       ("write_report", {"content": _human_report(CLAIM)}), ("turn_end", {"summary": "filed"})])
    child_net.load([_children({"alpha": _filed(), "bravo": _filed()})] * 4)
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Human(), resume=False), timeout=300))
    kept = _cut_ledger(tmp_path, lambda rows: next(i for i, r in enumerate(rows)
                                                   if r["event"] == "unit.spawn" and r["actor"] == "bravo"))

    reviewer_net, child_net = _fresh_nets(monkeypatch)
    reviewer_net.load([wait, _spawn("charlie"), wait, ("write_report", {"content": _human_report(CLAIM)}),
                       ("turn_end", {"summary": "filed"})])
    child_net.load([_children({"charlie": _filed()})] * 2)
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Human(), resume=True),
                                          timeout=300))
    assert result.verdict.title and not reviewer_net.errors and not child_net.script
    later = _ledger(tmp_path)[len(kept):]
    assert [(r["data"]["instance"], r["data"]["turn"]) for r in later if r["event"] == "spawn.report"] == [
        ("bravo", "not_run"), ("charlie", "filed")]
    assert not _refusals(later)


@pytest.mark.slow
def test_a_rebrief_past_the_restart_intensity_is_refused_on_its_own_line(tmp_path, monkeypatch):
    """One failure is enough (``{failures: 1, window: 1}``): the parent's re-brief of the child that failed
    is refused, rule ``restart_intensity`` on ``rebrief.refused``, and the human told by notify."""
    from tests.invariants.drivers import CLAIM
    from tests.invariants.test_drivers import _bad_request
    from tests.test_spawn import _human_report, _ledger, _research_run
    from tests.test_spawn_resume import _launch

    reviewer_net, child_net, _product, run_id = _research_run(
        tmp_path, monkeypatch, config={"restart_intensity": {"failures": 1, "window": 1}})
    human = _Human()
    answers: list[str] = []
    reviewer_net.load([_spawn("alpha"), ("wait_for_reply", {"timeout_s": 120}),
                       ("rebrief", {"child": "alpha", "brief": "brief-alpha: count them again."}),
                       _seen(answers, ("write_report", {"content": _human_report(CLAIM)})),
                       ("turn_end", {"summary": "filed"})])
    child_net.load([_bad_request()])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=False), timeout=300))

    assert result.verdict.title and not reviewer_net.errors and not child_net.script
    rows = _ledger(tmp_path)
    assert ("rebrief was refused: restart_intensity: 1 of your last 1 child turns ended without a report "
            "(alpha brief/1)") in answers[-1]
    (refused,) = _refusals(rows, "rebrief.refused")
    assert (refused["instance"], refused["told"], refused["delivered"]) == ("alpha", "human", True)
    assert [t["data"]["key"] for t in rows if t["event"] == "spawn.task"] == ["brief/1"]
    assert human.restart() == [
        "reviewer's rebrief was refused because 1 of its last 1 child turns ended without a report (alpha brief/1). "
        "reviewer was told to file what it has or ask you; /steer reviewer <text> gives it direction, and your reply "
        "to its report starts its count afresh."]


def _last_result(sent) -> str:
    return str(sent.messages[-1].results[-1].content)


@pytest.mark.slow
def test_a_message_resume_keeps_the_window_a_new_brief_starts_it_afresh_and_a_widening_regrant_is_refused(
        tmp_path, monkeypatch):
    """Main's rulings D1 and D2, one failure enough (``{failures: 1, window: 5}``). ``mid`` (spawned) runs
    w0 (files) and w1 (fails) on its first brief: its next spawn is refused, a regrant widening w0's spawn
    list too, a narrowing one is not. Its parent's message resumes it: still refused. Its parent's re-brief
    begins a new piece of work: its spawn starts a child."""
    from tests.invariants.drivers import CLAIM
    from tests.invariants.test_drivers import _bad_request
    from tests.test_spawn import _human_report, _ledger, _research_run
    from tests.test_spawn_resume import _launch

    reviewer_net, child_net, _product, run_id = _research_run(
        tmp_path, monkeypatch, config={"restart_intensity": {"failures": 1, "window": 5}})
    mid = "mid"
    answers: dict[str, str] = {}
    wait = ("wait_for_reply", {"timeout_s": 120})

    def seen(label, item):
        def call(sent):
            answers[label] = _last_result(sent)
            return item
        return call

    filed_review = [("write_report", {"content": _human_report(CLAIM)}), ("turn_end", {"summary": "filed"})]
    scripts = {mid: [_spawn("w0"), wait, _spawn("w1"), wait, _spawn("w2"),
                     seen("first", ("regrant", {"child": "w0", "grant": {"spawn": ["analyst"]}})),
                     seen("widen", ("regrant", {"child": "w0", "grant": {}})),
                     seen("narrow", filed_review[0]), filed_review[1],
                     # Resumed by its parent's message: the same piece of work.
                     _spawn("w3"), seen("resumed", ("turn_end", {"summary": "answered"})),
                     # Its second brief: a new piece of work.
                     _spawn("w4"), wait, *filed_review],
               "w0": _filed(), "w1": [_bad_request()], "w4": _filed()}
    child_net.load([_children(scripts)] * 40)

    def ledger_has(event, actor, **fields):
        return any(r["event"] == event and r["actor"] == actor and all(r["data"].get(k) == v for k, v in fields.items())
                   for r in _ledger(tmp_path))

    steps = iter([
        (lambda text: text.count(f"[Report from {mid}]") >= 1, ("message", {"to": mid, "text": "Try once more."})),
        (lambda text: ledger_has("unit.turn.end", mid, action="resume"),
         ("rebrief", {"child": mid, "brief": "brief-mid: now count the columns."})),
        (lambda text: text.count(f"[Report from {mid}]") >= 2, filed_review[0]),
    ])
    pending = [next(steps)]

    def reviewer(sent):
        if not pending:
            return filed_review[1]
        ready, item = pending[0]
        if not ready(sent.user_text()):
            return wait
        pending[0:1] = [s for s in [next(steps, None)] if s is not None]
        return item

    reviewer_net.load([_spawn(mid, "reviewer", grant={"spawn": ["analyst"]}), *[reviewer] * 40])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Human(), resume=False),
                                          timeout=300))

    assert result.verdict.title and not reviewer_net.errors and not child_net.errors
    assert not any(scripts.values()), scripts
    rows = _ledger(tmp_path)
    assert answers["first"].startswith("spawn was refused: restart_intensity: 1 of your last 5"), answers
    assert answers["widen"].startswith("regrant was refused: restart_intensity: 1 of your last 5"), answers
    assert answers["narrow"].startswith("w0's grant is now spawn [], author_tools []"), answers
    assert answers["resumed"].startswith("spawn was refused: restart_intensity: 1 of your last 5"), answers
    refusals = [(r["event"], r["data"].get("rule")) for r in rows if r["actor"] == mid and r["event"].endswith(".refused")]
    assert refusals == [("spawn.refused", "restart_intensity"), ("regrant.refused", "restart_intensity"),
                        ("spawn.refused", "restart_intensity")]
    assert [r["data"]["instance"] for r in rows if r["event"] == "spawn.task" and r["data"]["parent"] == mid] == [
        "w0", "w1", "w4"], "w4 started on mid's second brief"
    # One alert to mid's parent (one newest failure), the later refusals recorded as told earlier.
    told = [r["data"]["delivered"] for r in rows if r["actor"] == mid and r["event"].endswith(".refused")]
    assert told == [True, "earlier", "earlier"]

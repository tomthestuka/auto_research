"""Freeze of a parent's stop of its own subtree (row S6 of the subtree-stop plan; CLAUDE.md §9.3.1, §9.3.4;
user rulings 2026-12-02/03; main's ruling Q1, 2026-12-03).

Each cell stops a child seat mid-turn through production's stop (``drivers.Run.stop``: its parent's
``rebrief``, then ``units.spawn.Spawner.stop``, the ``stop`` tool's entry, first warned, then confirmed) on
both legs, per seat kind that has a parent (the librarian and the coordinator under the reviewer, a working
analyst under the coordinator; the coordinator runs on both legs, as no seat holds the coding pipeline here):

1. a stopped unit files nothing and nothing is composed for it (§9.3.1: a unit's turn also ends when its
   parent stops it, recorded, nothing filed);
2. it stays stopped across the channel's resume (Q1: a text to it resumes no turn, a brief to it is refused);
3. a stop never widens its parent's citable scope (§9.3.4): what the child minted and never filed stays
   uncitable to the parent.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.invariants import drivers as d

#: The seat kinds a parent can stop (the reviewer is the root).
STOPPABLE = ("librarian", "lead", "worker")
#: The seat kind of each stoppable seat's parent (``drivers.PARENT_OF`` names the parent's instance).
PARENT_ROLE = {"librarian": "reviewer", "lead": "reviewer", "worker": "lead"}


def _write(run: d.Run, role: str, claim: str):
    write, _, _ = d.report_tools(role)
    return write, {"content": d.report_content(role, claim=claim)}


def _end(role: str):
    _, _, end = d.report_tools(role)
    return end, {"summary": "filed"}


def _lines(run: d.Run, event: str, actor: str | None = None) -> list[dict]:
    return [e for e in run.ledger_events() if e["event"] == event and actor in (None, e.get("actor"))]


@pytest.mark.parametrize("role", STOPPABLE)
def test_a_stopped_unit_files_nothing_and_nothing_is_composed_for_it(role, tmp_path):  # §9.3.1
    """The child writes its report's draft, then its model stalls; its parent stops it. No ``turn_end`` was
    accepted, no report was filed or handed to its parent, its parent's inbox holds nothing from it, and
    the stop is recorded: ``unit.stop`` and ``unit.end`` "stopped by <parent>"."""

    async def go():
        async with d.open_run(tmp_path) as run:
            stopped = await run.stop(role, [_write(run, role, d.CLAIM), d.HOLD], after=2)
            parent = PARENT_ROLE[role]
            return run, stopped, run.unit(role), d.SEAT_NAMES.get(parent, parent), run.inbox_of(parent)

    run, stopped, unit, parent, inbox = asyncio.run(go())
    turn = stopped.turn
    assert stopped.warning is not None and "holds open work" in stopped.warning
    assert unit in stopped.stopped and stopped.stopped[-1] == unit
    write, _, _ = d.report_tools(role)
    assert [r.is_error for r in turn.results_named(write)] == [False], "the premise: its draft was written"
    assert not turn.filed and turn.report is None
    assert not turn.outcome.filed
    assert not [e for e in turn.events if e["event"].endswith(".turn.accepted") and e.get("actor") == unit]
    assert not [e for e in turn.events if e["event"] == "spawn.report" and e["data"].get("instance") == unit]
    assert not [t for t in inbox if t.sender == unit], "something of the stopped unit reached its parent"
    assert len(_lines(run, "unit.stop", unit)) == 1
    assert [e["data"]["reason"] for e in _lines(run, "unit.end", unit)] == [f"stopped by {parent}"]
    assert run.report_file(role) is None, "a report was filed for the stopped unit"


@pytest.mark.parametrize("role", STOPPABLE)
def test_a_text_to_a_stopped_unit_resumes_no_turn(role, tmp_path):  # Q1: the channel's resume
    """After the stop, its parent's text to it is refused naming who stopped it, a brief to it is refused,
    and its model is sent nothing more."""

    async def go():
        async with d.open_run(tmp_path) as run:
            stopped = await run.stop(role, [d.HOLD])
            parent = PARENT_ROLE[role]
            parent_unit = d.SEAT_NAMES.get(parent, parent)
            sent_before = len(run.models[role].sent)
            reply, is_error = await run.router.send(parent_unit, run.unit(role), "Please go on.")
            briefed = await run.spawner.rebrief(parent_unit, run.unit(role), "Go on.", call="oracle-s6")
            await asyncio.sleep(0.2)  # a resume a text started would have called the model by now
            return stopped, parent_unit, reply, is_error, briefed, sent_before, len(run.models[role].sent)

    stopped, parent, reply, is_error, briefed, before, after = asyncio.run(go())
    assert stopped.turn.report is None
    assert is_error and f"stopped by {parent}" in reply.replace("stopped by you", f"stopped by {parent}"), reply
    assert briefed.is_error and "stopped" in briefed.text, briefed.text
    assert after == before, "a text or a brief resumed the stopped unit"


@pytest.mark.parametrize("role", ("librarian", "worker"))
def test_a_stop_never_widens_the_parents_citable_scope(role, tmp_path):  # §9.3.4
    """The child minted evidence of its own (a toolkit result, a paper) and was stopped before it filed.
    The parent's report citing that receipt is refused at ``turn_end`` as not a receipt it can cite, and
    files once the citation is gone."""
    letter = "r" if role == "worker" else "p"

    async def go():
        async with d.open_run(tmp_path) as run:
            stopped = await run.stop(role, [*run.evidence_steps(role), d.HOLD], after=len(run.evidence_steps(role)) + 1)
            handle = stopped.turn.handles(letter)[0]
            foreign = (f"{{{{{handle}#/ratio}}}}" if role == "worker" else f'{{{{{handle} "4.0" Table 2}}}}')
            parent = PARENT_ROLE[role]
            result = await run.turn(parent, [_write(run, parent, f"The ratio is {foreign}."), _end(parent),
                                             _write(run, parent, d.CLAIM), _end(parent)])
            return result, handle, parent

    result, handle, parent = asyncio.run(go())
    refused, accepted = result.results_named(d.report_tools(parent)[2])
    assert refused.is_error and f"cites {handle}, {d.NOT_CITABLE}" in refused.text, refused.text
    assert not accepted.is_error and result.filed and handle not in result.report.model_dump_json()

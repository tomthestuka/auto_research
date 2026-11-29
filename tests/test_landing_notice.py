"""After a landing (Phase 3 step 6, row K7; design §2.7; rulings 2026-11-28 Q1 and 5, 2026-11-29).

Slow: production's wiring and turns on the fixture toolkit (``tests/invariants/drivers``: the seats
wired by ``wire_seats``, the provider network, the author process and the co-lead's network
scripted; the real CI pipeline in its jail, the review hook, the merge queue, the REPLs in their
jails over their pinned toolkit views and the receipts they mint):

- a holder that runs the target reloads at its own commit and calls the new tool in the same turn,
  its receipt stamped with the landed commit;
- a peer keeps its pinned view while a kept turn of its is resumed (the new tool undeclared, its call
  stamped with the commit it pinned), then at its next fresh turn reads the ruled notice word for
  word, its view moved to the head and the new tool callable there, stamped with the landed commit.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.fixtures.toolkit import git
from tests.invariants.drivers import (
    NEW_TOOL, brief_step, coder_edit, open_run, review_script, submit_step, tool_named,
)

pytestmark = pytest.mark.slow

_SCRIPTS = dict(coder=[coder_edit()], colead=review_script(True),
                compactor=["The coder added the tool and its test."])


def _commits(turn) -> list[str | None]:
    """The toolkit commit each toolkit result the turn minted under its own source stamps, in order."""
    return [turn.receipts.get(handle).toolkit_commit for handle in turn.handles("r")
            if turn.receipts.get(handle).toolkit]


def _declares(turn, suffix: str) -> bool:
    return any(name.endswith(suffix) for sent in turn.sent for name in sent.tools)


def test_a_holder_running_the_target_calls_its_new_tool_in_the_same_turn(tmp_path):
    async def go():
        async with open_run(tmp_path, pipeline=True, config={"tool_author_submit_cap": 1}, holder="worker") as run:
            head = git(run.toolkit_root, "rev-parse", "HEAD").strip()
            call = lambda sent: (tool_named(sent, NEW_TOOL), {"csv_path": str(run.product)})  # noqa: E731
            turn = await run.turn("worker", [brief_step(), submit_step(), call, *run.file_script("worker")],
                                  **_SCRIPTS)
            return run, turn, head, git(run.toolkit_root, "rev-parse", "HEAD").strip()

    run, turn, head, tip = asyncio.run(go())
    assert turn.error is None and turn.filed, [(r.name, r.text) for r in turn.tool_results]
    assert tip != head and len(turn.commits()) == 1
    # The commit's answer says the tool is callable now and that the REPL restarted on it.
    (submitted,) = turn.results_named("submit_for_review")
    assert f"now reads at {tip[:10]}" in submitted.text and "callable in this turn" in submitted.text
    assert "earlier variables are gone" in submitted.text
    # The new tool ran in the same turn, in a REPL on the landed commit: its receipt stamps that commit.
    ran = turn.results_named(turn.declared(NEW_TOOL))
    assert len(ran) == 1 and not ran[0].is_error, ran
    assert _commits(turn)[-1] == tip
    (moved,) = [e["data"] for e in turn.events if e["event"] == "unit.toolkit.view"]
    assert (moved["from"], moved["commit"], moved["why"]) == (head, tip, "commit")
    # The holder is told no notice of its own chain; the notice line names the chain for the others.
    (notice,) = [e["data"] for e in turn.events if e["event"] == "pipeline.chain.notice"]
    assert notice["holder"] == run.unit("worker") and notice["succeeded"] == [NEW_TOOL]


def test_a_peer_keeps_its_view_mid_turn_and_takes_the_landing_with_the_ruled_notice_at_its_next_fresh_turn(tmp_path):
    async def go():
        async with open_run(tmp_path, pipeline=True, config={"tool_author_submit_cap": 1}) as run:
            root = run.toolkit_root
            head = git(root, "rev-parse", "HEAD").strip()
            first = await run.turn("worker", [*run.evidence_steps("worker"),
                                              *run.file_script("worker", tool_request=NEW_TOOL)])
            lead = await run.turn("lead", [brief_step(), submit_step(), *run.file_script("lead")],
                                  handed=[first], **_SCRIPTS)
            tip = git(root, "rev-parse", "HEAD").strip()
            # A text resumes the worker's kept turn: no fresh turn, so its view stays where it was.
            resumed = await run.resume("worker", [*run.evidence_steps("worker"), ("turn_end", {"summary": "read"})],
                                       text="Please run your summary once more.")
            call = lambda sent: (tool_named(sent, NEW_TOOL), {"csv_path": str(run.product)})  # noqa: E731
            fresh = await run.turn("worker", [call, *run.file_script("worker")])
            return run, head, tip, first, lead, resumed, fresh

    run, head, tip, first, lead, resumed, fresh = asyncio.run(go())
    assert lead.filed and len(lead.commits()) == 1 and tip != head
    assert first.filed and _commits(first) == [head]
    (started,) = [e["data"] for e in first.events if e["event"] == "unit.turn.start"]
    assert started["toolkit"] == head  # the turn's start names the commit its REPL reads
    # Mid-turn (a kept turn resumed by a text): the landed tool is not declared, and the call stamps
    # the commit the REPL pinned, not the checkout's new HEAD.
    assert resumed.error is None and not _declares(resumed, NEW_TOOL)
    assert _commits(resumed) == [head]
    assert not any(e["event"] == "unit.toolkit.view" for e in resumed.events)
    # The next fresh turn: the view moved first, the ruled notice word for word at the end of its
    # first message, the tool declared and callable there, stamped with the landed commit.
    expected = (f"{run.unit('lead')} has proposed addition of the toolkit: {NEW_TOOL}, of which "
                f"{NEW_TOOL} were added and available now.")
    opening = fresh.sent[0].messages[-1].content
    assert opening.endswith("\n\n" + expected), opening[-400:]
    assert fresh.sent[0].user_text().count(expected) == 1
    assert fresh.filed and _declares(fresh, NEW_TOOL) and _commits(fresh) == [tip]
    (moved,) = [e["data"] for e in fresh.events if e["event"] == "unit.toolkit.view"]
    assert (moved["from"], moved["commit"], moved["why"]) == (head, tip, "fresh_turn")
    # The notice is told once: the resumed turn read none, and the lead (its holder) reads its own never.
    assert expected not in "\n".join(s.user_text() for s in resumed.sent)

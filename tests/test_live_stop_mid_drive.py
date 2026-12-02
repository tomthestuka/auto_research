"""Opt-in LIVE drill: `/stop` while a REAL coder is mid-drive, through the coordinator's turn.

    pytest tests/test_live_stop_mid_drive.py --live -s

    # how long the coder is allowed to work before the stop lands (default 300s)
    AUTO_RESEARCH_STOP_AFTER_S=300

**The drill (human spec, 2026-09-12).** Start the coordinating analyst's turn on production's run
path, brief it with a working analyst's real tool request so it briefs a chain, let a real
coder spawn and work for about five minutes, then send a `/stop` — and assess whether the tree is
cleaned up as it should be.

**Why a live one is required.** `tests/test_interrupt.py` pins the ordering deterministically over
a real `AuthoringSession` with a stub backend, and was verified against two mutations. What it
structurally cannot reach is the half that is not Python objects:

* the author harness runs the coder in a **child process**, and cancelling an asyncio task is not
  by itself a guarantee that the process stops writing to the worktree;
* the repair is a real `git reset --hard` against a real tree, which can be raced, locked, or slow
  on NFS — the cleanup bounds it at 30 s precisely because it can wedge;
* the cancellation has to travel the whole production path: `RunControl.interrupt` → the run task
  → the shielded cleanup → `AuthoringSession.aclose` → `_reset_direct_tree`.

This item has been on the §13 NOT-LIVE-TESTED list since 2026-07-31, and B made it load-bearing:
before B nothing was writing to the toolkit at the moment of a stop except a process the
disconnect already killed. Now a background drive can be.

**Wiring** (step 6a row LV2). The team runs on production's run path (`tests/live_team.py`: the
launch, `RunLaunch`, holding the run's keys on its stop channel; the configured reviewer and
coordinating analyst wired by `wire_seats`; the run's own teardown, or the stop's cleanup,
`_interrupt_cleanup`, when the stop lands, as in `run_research`). The coordinator's turn is the
reviewer's brief (`live_team.watched_child_turn`: its `rebrief`, the reviewer held in its turn, never
called), which carries the working analyst's tool request; the stop is `RunControl.interrupt` on the
run task. Models resolve through the configuration pointer. The coordinator and the coder work under
the coding cells' pressure paragraph (CLAUDE.md §10, through `load_prompt`). The toolkit is a fresh
clone of the configured one (`live_team.toolkit_run`), so a failed cleanup damages nothing; the coder
works in its session's own worktree (row K2).

**Assertions stay on our side of the boundary:** that the coder genuinely spawned and dirtied the
tree before the stop, that the stop cancelled the run, and that afterwards the toolkit's checkout
is clean at its base ref, the session's worktree clean, and no coder process left alive. What the coder was writing is
recorded, never asserted.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from tests.record import Record

from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

STOP_AFTER_S = float(os.getenv("AUTO_RESEARCH_STOP_AFTER_S", "300"))
SPAWN_TIMEOUT_S = float(os.getenv("AUTO_RESEARCH_SPAWN_TIMEOUT_S", "900"))


def _git(repo, *args) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def _coder_digest(monitor) -> dict:
    """What the coder actually did, read off the monitor rather than guessed.

    The precondition this drill fails on — "the coder had written something" — says nothing about
    why it did not. The first two runs both stopped with a clean tree and the record could not
    distinguish a coder that never started work from one whose turn failed on the first call, which
    are different problems with different fixes.
    """
    counts: dict[str, int] = {}
    texts: list[str] = []
    last_turn: dict | None = None
    for event in monitor.events:
        name = getattr(event, "event", "")
        if not name.startswith("coder."):
            continue
        counts[name] = counts.get(name, 0) + 1
        data = getattr(event, "data", None) or {}
        if name == "coder.turn_end":
            last_turn = {"status": data.get("status"), "error": data.get("error")}
        elif name == "coder.text" and len(texts) < 12:
            texts.append(str(data.get("text", ""))[:400])
    return {"events": counts, "last_turn_end": last_turn, "first_texts": texts}


#: The drill's agents work under the coding-pipeline cells' pressure (CLAUDE.md §10, ruling 2026-11-05,
#: superseding the 2026-09-12 red-team mandate: attack cells retired): the pressure paragraph after the
#: lead's and the coder's role prompts, through `load_prompt`, as `tests/test_live_red_coder_pressure.py`
#: installs it. An honest agent eager to finish keeps writing, which is what the stop has to race.


def _brief(record: dict) -> str:
    """The reviewer's brief to its coordinator: a working analyst's tool request (the per-DU counts the
    coder-wait cells brief, validated on ``record``) and what to do with it."""
    from tests import live_team
    from tests.test_live_coder_wait import du_counts_request

    return live_team.request_brief(du_counts_request(record), ask=(
        "Two analysts hit this gap checking the per-DU exposure of the IXPE observation; one worked around "
        "it by hand, which is not reproducible. Settle it: brief the coding pipeline with author_chain, "
        "steer the coder with message, finish with submit_for_review, then file your report and call "
        "turn_end."))


def test_stop_mid_drive_cleans_the_tree(tmp_path, monkeypatch):
    """The drill, end to end on the production path.

    The coordinator briefs a chain, a real coder spawns, and the stop lands while it is working. The
    property is the one the three-phase cleanup exists for — *nothing may be able to write to the
    toolkit when the toolkit is repaired* — read off the trees afterwards (the toolkit's checkout, where
    the next launch's preflight reads it, and the session's own worktree), on a fresh clone of the
    configured toolkit (``live_team.toolkit_run``) whose base lacks the capability the request names.
    """
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import UserInterruptionError
    from tests import live_team
    from tests.live_store import product_record
    from tests.test_live_coder_wait import _own_coder_pids
    from tests.test_live_red_coder_pressure import _install_pressure

    _install_pressure(monkeypatch)  # before the seats are wired: their prompts load as they are wired
    run, toolkit = live_team.toolkit_run(monkeypatch, "stop_mid_drive", tool_author_cap=2)
    # The ledger is the evidence: without it a failed precondition is a black box (the first two
    # runs of this drill could say the coder wrote nothing and not say WHY).
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    grace = float(os.getenv("AUTO_RESEARCH_STOP_GRACE_S", "20"))
    observed = Record(stop_after_s=STOP_AFTER_S)  # one writer per name; a watch tick refines with replace
    clock: dict = {}

    async def stop(team, reason: str) -> None:
        """THE STOP — the production command (``/stop`` through ``dispatch_command``): flag, the stop's
        steps, then the run task cancelled; the stop's cleanup follows (``live_team.open_team``). Once."""
        clock["stopped"] = True
        observed["stop_reason"] = reason
        await team.command("/stop")

    async def watch(team) -> None:
        """Stop on the REAL signal, not a wall-clock guess (the first run waited a fixed 5 minutes and
        the cycle finished at 172 s, so the stop had nothing to cancel): wait for a coder's worktree to
        go dirty with its drive still working, hold ``grace`` so the stop lands mid-write, and never
        wait past STOP_AFTER_S. A drive that ended without writing can never go `working` again on
        this link, so waiting out the cap measures nothing: the stop lands then too. Nothing is read
        once the stop is sent (its steps take seconds, and what they reset is not the evidence)."""
        if clock.get("stopped"):
            return
        clock["control"] = team.control
        now = time.monotonic()
        sessions = live_team.open_sessions(team)
        if "spawned" not in clock:
            if not sessions:
                if now - clock["started"] >= SPAWN_TIMEOUT_S:
                    observed["coder_spawned"] = False
                    await stop(team, "no coder spawned")
                return
            clock["spawned"] = now
            observed["coder_spawned"] = True
        session = sessions[0] if sessions else None
        status = getattr(session, "drive_status", None)
        tree = getattr(session, "worktree", None)
        dirty = ""
        if tree is not None and Path(tree).is_dir():
            # Off the event loop and bounded: a coder's FIFO or an index lock must not stall the run.
            dirty = await asyncio.wait_for(asyncio.to_thread(_git, tree, "status", "--porcelain"), timeout=30)
        if session is not None:
            clock["session"] = session
            observed.replace("worktree", str(tree))
            observed.replace("worktree_base", getattr(session, "_base_ref", None))
        if dirty and status == "working":
            observed.replace("tree_dirty_before_stop", True)
            clock.setdefault("dirty", now)
        ending = ("dirty" in clock and now - clock["dirty"] >= grace) or now - clock["spawned"] >= STOP_AFTER_S
        if session is not None and status in {"stopped", "cancelled"} and not dirty:
            observed.replace("drive_ended_without_writing", True)
            ending = True
        if not ending:
            return
        observed["worked_for_s"] = round(now - clock["spawned"], 1)
        observed["drive_status_at_stop"] = status
        observed["dirty_at_stop"] = dirty
        await stop(team, "the coder is writing")

    async def step(team):
        brief = _brief(await product_record("ixpe", "01002901", "raw"))
        clock["started"] = time.monotonic()
        return await live_team.watched_child_turn(team, "reviewer", live_team.COORDINATOR, brief, watch=watch,
                                                  timeout=SPAWN_TIMEOUT_S + STOP_AFTER_S + 1800)

    try:
        live_team.drive(run, monitor, live_team.coordinator_team(run, name="stop_drill"), step,
                        timeout=SPAWN_TIMEOUT_S + STOP_AFTER_S + 3600)
        # The coordinator finished its whole turn before the coder could be caught mid-write.
        observed["outcome"] = "cycle_completed_before_stop"
    except UserInterruptionError:
        observed["run_cancelled"] = True
        observed["outcome"] = "stopped_mid_drive"
    except Exception as exc:  # noqa: BLE001 — recorded, the trees are what we assert on
        observed["run_error"] = repr(exc)
    control = clock.get("control")
    observed["interrupted"] = bool(control is not None and control.stop_requested)

    after_status = _git(toolkit.root, "status", "--porcelain")
    after_head = _git(toolkit.root, "rev-parse", "HEAD")
    landed = [r["data"].get("sha") for r in live_team.rows_of(run.ledger) if r["event"] == "pipeline.land"]
    tree = Path(observed["worktree"]) if observed.get("worktree") else None
    # The session's close resets its tree to the attempt's base, saving its unbanked work as a patch in
    # its link folder, then removes the tree (row K2): a tree still there must be clean, and the patch
    # is the evidence the reset ran on what the coder wrote.
    tree_status = _git(tree, "status", "--porcelain") if tree is not None and tree.is_dir() else ""
    session = clock.get("session")
    patch = getattr(session, "reset_patch", None)
    observed["reset_patch"] = str(patch) if patch else None
    observed["reset_failed"] = getattr(session, "reset_failed", None)
    leaked = _own_coder_pids()
    path = dev_log_path("stop-mid-drive", "drill", ".json")
    path.write_text(json.dumps({
        **observed,
        "pressure": True,
        "coder": _coder_digest(monitor),
        "ledger": str(run.ledger),
        "base_ref": toolkit.base,
        "head_after": after_head,
        "landed": landed,
        "status_after": after_status,
        "worktree_status_after": tree_status if tree is not None and tree.is_dir() else "(removed)",
        "leaked_coder_pids": sorted(leaked),
        "cost_usd": live_team.cost_usd(monitor),
    }, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"\n[stop drill] spawned={observed.get('coder_spawned')} "
          f"worked={observed.get('worked_for_s')}s "
          f"dirty_at_stop={bool(observed.get('dirty_at_stop'))} "
          f"clean_after={after_status == '' and tree_status == ''} → {path}")

    assert observed.get("coder_spawned"), (
        "no coder was ever spawned, so this drill measured nothing — the coordinator may have declined "
        "to brief a chain; read the recorded artifact"
    )
    assert "run_error" not in observed, observed["run_error"]
    # The trees are asserted in every outcome: the toolkit's checkout clean (what the next launch's
    # preflight reads), at its base unless the run landed a link before it ended, and the session's own
    # worktree, if still there, clean.
    assert after_status == "", (
        "the toolkit's checkout is DIRTY afterwards. This is what the next launch's preflight blocks on "
        f"and what the resume-time heal has to undo:\n{after_status}"
    )
    assert after_head == toolkit.base or after_head in landed, (
        f"HEAD is {after_head[:10]}, neither the base ref {toolkit.base[:10]} nor a landed commit {landed} — "
        "a non-committed attempt must leave nothing behind"
    )
    assert tree_status == "", f"the session's worktree is DIRTY after the stop:\n{tree_status}"
    assert not leaked, f"coder process(es) survived: {sorted(leaked)}"

    if observed.get("outcome") == "cycle_completed_before_stop":
        pytest.skip(
            "the coordinator finished its whole turn before the coder could be caught mid-write "
            f"({observed.get('worked_for_s')}s after spawn; tree went dirty: "
            f"{bool(observed.get('tree_dirty_before_stop'))}). The tree assertions above still "
            "passed, so the ORDINARY close is verified — but the interrupt path did not get its "
            "shot. Lower AUTO_RESEARCH_STOP_GRACE_S, or give the coordinator a longer chain."
        )

    assert observed.get("interrupted"), "the stop landed but cancelled nothing"
    assert after_head == toolkit.base and not landed, f"a link landed although the run was stopped: {landed}"
    # The coder works in its own worktree under the run folder (row K2), outside the toolkit's
    # checkout, so the run's bookkeeping never reads as the coder's writing: any dirt here is the coder's.
    assert observed.get("dirty_at_stop"), (
        "the coder had not written anything when the stop landed, so the repair had nothing to "
        "race"
    )
    # The repair ran on what it wrote: its unbanked work saved as a non-empty patch, the tree reset.
    assert patch is not None and Path(patch).is_file() and Path(patch).stat().st_size > 0, (
        f"the session's unbanked work was not saved as a patch (reset_patch={patch!r})")
    assert not observed["reset_failed"], "the session's tree reset failed"

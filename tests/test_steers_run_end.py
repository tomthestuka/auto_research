"""Module ui_harness row H6: a steer still pending when a run ends.

A finished run is not resumable (``graph.router.resume_refusal``: a ledger holding ``run.finish``), so a
steer the human sent an agent that never took another step can never be delivered: at a finished run's
end production records it cleared, ``inbox.cleared {to, msg_ids, reason: "the run ended"}``, before the
agent's ``unit.end``, and the run view reads it not delivered. A ``/stop``ped run and a failed one (a run
incident) are resumable: the steer stays pending on the ledger and the resume delivers it
(``inbox.shown``).

```
steer ─► inbox.put{to, msg_id} ─┬─ the run finishes ─► inbox.cleared{to, msg_ids, "the run ended"} ─► unit.end
                                ├─ /stop ──────────────┐
                                └─ a run incident ─────┴─► pending ─► run_research(resume=True) ─► inbox.shown
```

Production's ``run_research`` on the spawn tests' scripted run (``tests/test_spawn.py``), the root's provider
network scripted; the steer sent through production's command (``hitl.commands.dispatch_command``,
``/steer <id> <text>`` with the id ``/help`` prints) while the human reads the root's filed report (finished),
or from inside the root's model call that ``/stop``s or fails account-wide; read back from the ledger and
through production's fold (``ui.server.fold.RunView``). Slow.

Why the finished case steers the root while the human reads its report, not in the model call that returns its
``turn_end``: a text reaching a seat in the batch that files is drained there, handed back and wakes the seat
once its turn is over (D5, ``hitl.router.SeatRouter.wake``), racing the run's end; a human ``/steer`` to an
idle seat only queues (``hitl.commands.steer_unit``), so a steer sent once the root's turn is over is read by
no step of a run whose human answers "done"."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

STEER = "Use the 2-8 keV band."
ROOT = "reviewer"


def _rows(tmp_path: Path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]


async def _steer_root(human) -> None:
    """``/steer <id> <STEER>`` to the root through the production command, the id read from the roster."""
    from auto_research.hitl.commands import dispatch_command

    ctx = human.context
    ids = [i for i, (_team, key, _model, _summary) in enumerate(ctx.roster(), start=1) if key == ROOT]
    reply = await dispatch_command(f"/steer {ids[0]} {STEER}", ctx)
    assert "queued" in reply, reply


def _steer_put(rows: list[dict]) -> dict:
    (put,) = [r for r in rows if r["event"] == "inbox.put" and r["data"].get("from") == "human"
              and r["data"].get("text") == STEER]
    return put


def _steers(rows: list[dict]) -> list[tuple]:
    """The root's steers as production's fold reads them: ``(text, state, reason)``."""
    from tests.test_ui_server_launch_nav import _fold

    view, _ = _fold(rows, alive=False)
    (root,) = [e.data for e in view.snapshot() if e.type == "unit" and e.data.instance == ROOT]
    return [(s.text, s.state, s.reason) for s in root.steers]


class _Unauthorized(Exception):
    """A provider's 401: an account-wide failure (a run incident, not the agent's)."""

    status_code = 401


def _premise(rows: list[dict], msg_id: str) -> None:
    """The root took no step after the steer reached its inbox: no batch it was shown names the steer."""
    assert not [r for r in rows if r["event"] == "inbox.shown" and msg_id in r["data"]["msg_ids"]], \
        "the root was shown the steer: the case needs a steer no step of the run reads"


class _SteersWhileReading:
    """The human channel (``tests.doubles.DoneConnector``) whose person steers the root through ``/steer``
    while reading its filed report, then answers "done"."""

    def __init__(self) -> None:
        from tests.doubles import DoneConnector

        self._done = DoneConnector()

    @property
    def context(self):
        return self._done.context

    def attach_commands(self, ctx) -> None:
        self._done.attach_commands(ctx)

    async def __call__(self, query):
        await _steer_root(self)
        return await self._done(query)


@pytest.mark.slow
@pytest.mark.xfail(strict=True, reason="row H6: a finished run leaves a pending steer queued forever")
def test_h6_a_steer_pending_when_the_run_finishes_is_cleared_before_its_agents_end(tmp_path, monkeypatch):
    """The human steers the root while reading its filed report, then answers "done": no step of the root reads
    the steer (the steer wakes no idle seat) and the run finishes. At its end the steer is recorded cleared,
    "the run ended", before the root's ``unit.end``, and the run view reads it not delivered, saying why."""
    from tests.invariants.drivers import CLAIM
    from tests.test_spawn import _human_report, _launch, _research_run

    reviewer_net, _child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    human = _SteersWhileReading()
    reviewer_net.load([("write_report", {"content": _human_report(CLAIM)}), ("turn_end", {"summary": "filed"})])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human=human), timeout=300))
    assert result.verdict.title and not reviewer_net.errors, reviewer_net.errors
    rows = _rows(tmp_path)
    msg_id = _steer_put(rows)["data"]["msg_id"]
    _premise(rows, msg_id)
    cleared = [i for i, r in enumerate(rows) if r["event"] == "inbox.cleared" and msg_id in r["data"]["msg_ids"]]
    assert len(cleared) == 1, "the pending steer is recorded cleared once"
    assert rows[cleared[0]]["data"] == {"to": ROOT, "msg_ids": [msg_id], "reason": "the run ended"}
    ends = [i for i, r in enumerate(rows) if r["event"] == "unit.end" and r["actor"] == ROOT]
    assert ends and all(i > cleared[0] for i in ends), "the clear comes before the root's unit.end"
    assert _steers(rows) == [(STEER, "not_delivered", "the run ended")]


def _resumed(rows: list[dict], first: int, msg_id: str) -> None:
    """The first leg left the steer pending (no clear, the view reads it queued); the resume showed it to the
    root (``inbox.shown`` naming it) and the view reads it delivered."""
    assert not [r for r in rows if r["event"] == "inbox.cleared" and msg_id in r["data"]["msg_ids"]], \
        "a resumable run keeps its pending steer"
    assert _steers(rows[:first]) == [(STEER, "queued", None)]
    shown = [r for r in rows[first:] if r["event"] == "inbox.shown" and msg_id in r["data"]["msg_ids"]]
    assert [r["data"]["to"] for r in shown] == [ROOT], "the resume delivers the steer once, to the root"
    assert _steers(rows) == [(STEER, "delivered", None)]
    assert rows[-1]["event"] == "run.end" and rows[-1]["data"]["status"] == "finished"


def _resume(tmp_path: Path, monkeypatch, run_id: str):
    """The second leg, in a fresh process's objects: the root's turn goes on and files."""
    from auto_research.models import registry
    from tests.doubles import DoneConnector
    from tests.invariants import drivers
    from tests.invariants.drivers import CLAIM
    from tests.test_spawn import _human_report, _launch, _overseer_network

    reviewer_net, child_net, human = drivers.ScriptedProvider(), drivers.ScriptedProvider(), DoneConnector()
    overseer = _overseer_network()
    monkeypatch.setattr(registry, "provider_for",
                        lambda vendor: {"openai": child_net, "google": overseer}.get(vendor) or drivers._Unscripted(vendor))
    seen: list[str] = []

    def write(sent):
        seen.append(sent.user_text())
        return ("write_report", {"content": _human_report(CLAIM)})

    reviewer_net.load([write, ("turn_end", {"summary": "filed"})])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human=human, resume=True), timeout=300))
    assert result.verdict.title and not reviewer_net.errors, reviewer_net.errors
    assert STEER in seen[0], "the root's first step after the resume reads the steer"


@pytest.mark.slow
def test_h6_a_steer_pending_at_a_stop_stays_pending_and_the_resume_delivers_it(tmp_path, monkeypatch):
    """The human steers the root and ``/stop``s the run in the same model call: a stopped run is resumable, so
    the steer stays pending, and the resume shows it to the root at its first step."""
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError
    from tests.doubles import DoneConnector
    from tests.invariants.drivers import CLAIM
    from tests.test_spawn import _human_report, _launch, _research_run

    reviewer_net, _child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    human = DoneConnector()

    async def steer_and_stop(sent):
        await _steer_root(human)
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    reviewer_net.load([("write_report", {"content": _human_report(CLAIM)}), steer_and_stop])
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human=human), timeout=300))
    first = _rows(tmp_path)
    assert first[-1]["data"]["status"] == "stopped"
    msg_id = _steer_put(first)["data"]["msg_id"]
    _premise(first, msg_id)
    _resume(tmp_path, monkeypatch, run_id)
    _resumed(_rows(tmp_path), len(first), msg_id)


@pytest.mark.slow
def test_h6_a_steer_pending_at_a_run_incident_stays_pending_and_the_resume_delivers_it(tmp_path, monkeypatch):
    """The human steers the root in a model call its provider refuses account-wide (a 401: a run incident, the
    run fails): a failed run is resumable, so the steer stays pending, and the resume shows it to the root."""
    from auto_research.harness.loop import ModelCallFailed
    from tests.doubles import DoneConnector
    from tests.invariants.drivers import CLAIM
    from tests.test_spawn import _human_report, _launch, _research_run

    reviewer_net, _child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    human = DoneConnector()

    async def steer_then_refused(sent):
        await _steer_root(human)
        return _Unauthorized("401")

    reviewer_net.load([("write_report", {"content": _human_report(CLAIM)}), steer_then_refused])
    with pytest.raises(ModelCallFailed) as failed:
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human=human), timeout=300))
    assert failed.value.account_wide
    first = _rows(tmp_path)
    assert first[-1]["data"]["status"] == "failed"
    msg_id = _steer_put(first)["data"]["msg_id"]
    _premise(first, msg_id)
    _resume(tmp_path, monkeypatch, run_id)
    _resumed(_rows(tmp_path), len(first), msg_id)

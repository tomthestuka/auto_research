"""The run's stop gate (row TT, main's ruling 2026-12-04): once the run's stop is requested (a ``/stop``,
or a channel failure ending the run), nothing new starts in any unit: no model request is sent and no
tool runs, while the stop's steps still close the children leaf to root before the run task's cancel.
What a unit had in flight is answered at that cancel, as before; a turn whose ``turn_end`` was accepted
delivers its filed report (the gate holds new work only). A parent's subtree stop keeps its own path
(``units.spawn``): this gate reads the run's stop alone.

Our loop awaits :meth:`StopGate.hold` right before each model call (``harness.loop``'s ``gate``); an
agent runtime's driver interrupts its session at a request made after the stop (``harness.driven``);
the door answers a call arriving after it "not run" (``guard.server.Door``). The harness takes the gate
as a duck-typed object and imports nothing of this module.
"""

from __future__ import annotations

import asyncio
from typing import Any

#: The door's answer to a call arriving once the run's stop is requested.
NOT_RUN = "{name} was not run: the run is stopping."

#: The ledger line a unit writes the first time it holds at the gate.
HELD_EVENT = "unit.stop.held"


class StopGate:
    """The run's stop as one unit sees it: ``run_control`` (``run_control.RunControl``) is the run's,
    ``record`` an awaitable ``(event, summary, data) -> None`` writing the unit's ledger line (``None``:
    no line)."""

    def __init__(self, run_control: Any, record: Any = None) -> None:
        self.run_control, self.record = run_control, record
        self._held = False

    def requested(self) -> bool:
        """Whether the run's stop (or a failure ending the run) is under way: requested, and its cancel of
        the run task not yet sent (``RunControl.cancel_sent``). Past that cancel the run is ending; a unit
        a caller keeps serving after it (the root, in the oracle's drivers) is not held."""
        control = self.run_control
        ending = bool(getattr(control, "stop_requested", False)) or getattr(control, "fatal", None) is not None
        return ending and not getattr(control, "cancel_sent", False)

    async def hold(self) -> None:
        """Return at once while no stop is requested; else start nothing: record the hold once, wait
        for the stop's own steps to end (the run task's cancel follows them, and a child's task is
        cancelled by them), and raise ``CancelledError`` for a task no cancel reached."""
        if not self.requested():
            return
        if not self._held and self.record is not None:
            self._held = True
            try:
                await self.record(HELD_EVENT, "holds at the run's stop: it starts nothing new", {})
            except Exception:  # noqa: BLE001 — a ledger line never defeats a stop
                pass
        stopping = getattr(self.run_control, "stopping", None)
        if stopping is not None and not stopping.done():
            await asyncio.shield(stopping)
        await asyncio.sleep(0)  # a cancel scheduled with call_soon (no stop steps) lands here
        raise asyncio.CancelledError("the run is stopping")


__all__ = ["HELD_EVENT", "NOT_RUN", "StopGate"]

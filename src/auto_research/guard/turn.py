"""One unit turn's exit state, owned by the guard (CLAUDE.md §2b, §9.3.1; Phase 3 step 3, T1).

The exit rules read this record, never a loop object: which terminal call the guard accepted, and
how many guarded calls are running. The guard writes it where ``turn_end`` is accepted
(``guard.report.execute_turn_end``; ``guard.channel.ChannelGuard`` for a resumed turn), so the same
rules hold behind the tool server's door with no harness loop (rows TS, DR).

- ``accept`` runs the turn's lock and records the accepted call: the lock and the acceptance are one
  step, so a report is locked exactly when its turn is accepted;
- ``running`` counts a guarded call for its duration (``in_flight``), what the door serialises a
  ``turn_end`` against (refused while any call is in flight); a terminal call is never counted, so
  it never counts against itself;
- ``saved`` and ``versions`` carry the report versions saved this turn to the door, which
  writes each call's own ``report.saved`` lines before its result (step 5 R2b, ``guard.report``);
  :data:`CALL` names the call the door is running, so a version is tagged with the call that saved it;
- ``close`` records the end the driver decided (an exhausted budget, a failure; step 3 DR2): from
  then on every call is refused (``guard.exit.refusal``) and ``accept`` raises, so a decided end and
  an accepted ``turn_end`` exclude each other. The driver and the door run on one event loop and
  ``execute_turn_end`` validates and accepts with no await between, so the check is atomic.

The rules over this record (the refusal of a call after an accepted ``turn_end``, the answer to a
unit that stops calling tools, the filing record) are ``guard.exit``'s.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


#: The id of the call the door is running in this task (``guard.server.Door.dispatch``), or ``None``.
CALL: ContextVar[str | None] = ContextVar("guard_call", default=None)


@dataclass
class TurnState:
    """The guard's record of one unit turn: ``accepted`` is ``(name, arguments)`` of the terminal
    call the guard accepted, or ``None``; ``in_flight`` is how many guarded non-terminal calls are
    running now (their callers count them with :meth:`running`; a terminal call is not counted).
    One per turn: a loop nested in a turn (the lead's authoring loop) has its own."""

    accepted: tuple[str, dict] | None = None
    in_flight: int = 0
    #: The end the driver decided for this turn (``"exhausted"``, ``"failed"``, ...), or ``None``.
    closed: str | None = None
    #: Told right after an acceptance is recorded (the driver of a turn on another runtime
    #: interrupts it there, step 3 DR3); ``None`` on our own loop.
    on_accept: Callable[[], None] | None = field(default=None, repr=False, compare=False)
    #: Report versions saved this turn whose ``report.saved`` line the door has still to write, each
    #: tagged ``call`` with the call that saved it (``guard.report.save_versions``; step 5 R2b).
    saved: list[dict[str, Any]] = field(default_factory=list, repr=False, compare=False)
    #: What each report's last version saved this turn holds (its bytes' sha256 and its state), by
    #: target (``result``, a brief id).
    versions: dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    #: The class of the turn's result report (``worker_report``, ``answer``, …; ``guard.report.
    #: save_versions``), which the door writes as ``class`` on the ``turn.accepted`` line.
    report_class: str | None = field(default=None, repr=False, compare=False)

    def accept(self, name: str, arguments: Mapping[str, Any],
               lock: Callable[[], None] | None = None) -> None:
        """Record ``name`` accepted with ``arguments``, after running ``lock`` (it locks every
        report of the turn). A second acceptance in one turn, or one after :meth:`close`, is a
        wiring fault of our own code (the exit rules refuse every call after either), raised as
        ``RuntimeError``."""
        if self.closed is not None:
            raise RuntimeError(
                f"{name} accepted after the turn was closed ({self.closed}): the exit rules refuse "
                "every call of a closed turn (guard.exit)"
            )
        if self.accepted is not None:
            raise RuntimeError(
                f"{name} accepted after {self.accepted[0]} in the same turn: the exit rules refuse "
                "every call after an accepted terminal call (guard.exit)"
            )
        if lock is not None:
            lock()
        self.accepted = (name, dict(arguments))
        if self.on_accept is not None:
            self.on_accept()

    def close(self, reason: str) -> bool:
        """Record the end the driver decided for this turn; the first reason stands. Returns whether
        this close decided the turn: ``False`` when it was closed already or its terminal call was
        accepted first, and then nothing changes (an accepted, locked report is never recorded as
        another end; every call after the acceptance is refused anyway)."""
        if self.closed is not None or self.accepted is not None:
            return False
        self.closed = reason
        return True

    @contextmanager
    def running(self) -> Iterator[None]:
        """Count one guarded non-terminal call in ``in_flight`` while it runs."""
        self.in_flight += 1
        try:
            yield
        finally:
            self.in_flight -= 1


__all__ = ["CALL", "TurnState"]

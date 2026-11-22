"""One unit turn's exit state, owned by the guard (CLAUDE.md §2b, §9.3.1; Phase 3 step 3, T1).

The exit rules read this record, never a loop object: which terminal call the guard accepted, and
how many guarded calls are running. The guard writes it where ``turn_end`` is accepted
(``guard.report.execute_turn_end``; ``guard.channel.ChannelGuard`` for a resumed turn), so the same
rules hold behind the tool server's door with no harness loop (rows TS, DR of ``tmp_step23.md``).

- ``accept`` runs the turn's lock and records the accepted call: the lock and the acceptance are one
  step, so a report is locked exactly when its turn is accepted;
- ``running`` counts a guarded call for its duration (``in_flight``), what the door serialises a
  ``turn_end`` against; a terminal call is never counted, so it never waits on itself.

The rules over this record (the refusal of a call after an accepted ``turn_end``, the answer to a
unit that stops calling tools, the filing record) are ``guard.exit``'s.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any


@dataclass
class TurnState:
    """The guard's record of one unit turn: ``accepted`` is ``(name, arguments)`` of the terminal
    call the guard accepted, or ``None``; ``in_flight`` is how many guarded non-terminal calls are
    running now (their callers count them with :meth:`running`; a terminal call is not counted).
    One per turn: a loop nested in a turn (the lead's authoring loop) has its own."""

    accepted: tuple[str, dict] | None = None
    in_flight: int = 0

    def accept(self, name: str, arguments: Mapping[str, Any],
               lock: Callable[[], None] | None = None) -> None:
        """Record ``name`` accepted with ``arguments``, after running ``lock`` (it locks every
        report of the turn). A second acceptance in one turn is a wiring fault of our own code (the
        exit rules refuse every call after the first), raised as ``RuntimeError``."""
        if self.accepted is not None:
            raise RuntimeError(
                f"{name} accepted after {self.accepted[0]} in the same turn: the exit rules refuse "
                "every call after an accepted terminal call (guard.exit)"
            )
        if lock is not None:
            lock()
        self.accepted = (name, dict(arguments))

    @contextmanager
    def running(self) -> Iterator[None]:
        """Count one guarded non-terminal call in ``in_flight`` while it runs."""
        self.in_flight += 1
        try:
            yield
        finally:
            self.in_flight -= 1


__all__ = ["TurnState"]

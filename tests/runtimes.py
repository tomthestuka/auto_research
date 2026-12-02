"""A scripted agent runtime (``harness.runtime.Runtime``) for tests of the driver and the oracle's
door leg (Phase 3 step 3, rows DR4 and OR).

:class:`ScriptedRuntime` runs its own loop as an agent SDK does, keeping its own conversation: each
model request is answered by ``respond(conversation, definitions)`` (by default the unit's own model
handle, so a seat's scripted provider network answers it from the same script items our loop would
read); each call it issues goes to the session's door (``SessionSpec.door``, the real door), a name
the door does not serve being one of the runtime's own tools (answered in place; with
``native_tools`` given, a name in neither is answered as an SDK answers a tool it does not have: an
error in its own words, :data:`NO_SUCH_NATIVE`, logged as its own); a door result's figures and
documents reach the next request on its tool result, as an SDK hands a tool's media to its model; its
own tool's result waits for the driver (``SessionSpec.checked``), as a post-tool hook does; a
request with no call ends its SDK turn (``Stopped``), unless the runtime has a stop hook and the
driver's stop policy blocks it. Steers join the conversation before the next request (``TextSampled``); ``hold_steers``
keeps them out of the next request (the E13 race: taken, never read). ``interrupt`` stops the turn
between steps. A request's failure is ``Failed``: the provider's error with the vendor named, any
other a failure of the runtime. ``fork`` asks the same model over the conversation plus the
instruction (tools declared, refused, the schema as structured output; row CX), ``reseed`` restarts
the conversation on the prompt and the history given.

Between steps the runtime waits until the driver has read its events, as a runtime waits on the
network: the driver's reactions (an interrupt after an accepted ``turn_end``) land where they would.

The class itself lives with every other double in ``tests/doubles.py`` (row T1, 2026-12-01); this module
keeps its factory and its names.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tests.doubles import NO_SUCH_NATIVE, ScriptedRuntime  # noqa: F401


def scripted(runtime: type[ScriptedRuntime] | None = None, **options: Any) -> Callable[[Any], ScriptedRuntime]:
    """A ``SessionDriver`` factory of :class:`ScriptedRuntime` (or ``runtime``) sessions with
    ``options`` (the factory's ``options`` dict, read at each build, so a test may change it between
    turns); each built session is kept on the factory's ``sessions`` list."""
    sessions: list[ScriptedRuntime] = []
    kind = runtime or ScriptedRuntime

    def factory(unit: Any) -> ScriptedRuntime:
        built = kind(unit, **factory.options)  # type: ignore[attr-defined]
        sessions.append(built)
        return built

    factory.sessions = sessions  # type: ignore[attr-defined]
    factory.options = dict(options)  # type: ignore[attr-defined]
    return factory


__all__ = ["NO_SUCH_NATIVE", "ScriptedRuntime", "scripted"]

"""A seat's tools with its quick channel, composed as ``AgentRole._react_loop`` composes them, for
executor-level tests only: the declared definitions, or one channel tool's call outside a loop. The
channel's rules on a seat's turn are tested through production seats (``tests/test_guard_channel.py``
on ``tests/invariants/drivers.py``).

The tool set is production's (``loop_hooks.tool_set`` over the provider, then
``Channel.tool_set`` from ``roles.seat_channel``); a call goes through the channel's hook and the
harness's own innermost layer, as the loop's wrap chain runs it. Only the loop around the call is
left out.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from auto_research.agents import loop_hooks
from auto_research.agents.roles import seat_channel
from auto_research.guard.channel import FREE_NAMES
from auto_research.harness.loop import ToolRun, _execute
from auto_research.models import ToolCall


class SeatSurface:
    """``provider`` composed with ``role``'s quick channel: ``tool_definitions()`` and
    ``execute(name, arguments)``."""

    def __init__(self, provider: Any, role: Any, *, resumed: bool = False,
                 declared: list[dict] | None = None, terminal: frozenset[str] = frozenset()) -> None:
        self.channel = seat_channel(role, provider, resumed=resumed, declared=declared)
        self.tools = loop_hooks.tool_set(provider, free=FREE_NAMES, terminal=terminal,
                                         channel=self.channel)

    def tool_definitions(self) -> list[dict]:
        return self.tools.definitions()

    async def execute(self, name: str, arguments: Mapping[str, Any]) -> Any:
        args = dict(arguments)
        run = ToolRun(call=ToolCall(id=f"t-{name}", name=name, arguments=args),
                      tool=self.tools.snapshot().get(name), arguments=args)
        return await self.channel.hook.wrap_tool(None, run, _execute)

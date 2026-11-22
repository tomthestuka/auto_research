"""A test helper: a production provider read through the loop's own tool set (Phase 3 step 1, B1).

No provider declares ``write_report``, ``edit_report`` or ``turn_end`` any more; the loop's tool set
(``agents.loop_hooks.tool_set``) composes them beside the provider. Tests that call a provider's
``execute(name, args)`` and read its ``tool_definitions()`` wrap the provider with
:func:`with_report_tools`, whose every call and every definition comes from that production tool set.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from auto_research.agents import loop_hooks
from auto_research.harness.tools import ToolOutcome


class ReportComposed:
    """``provider`` read through ``loop_hooks.tool_set`` (no caller flags): ``tool_definitions()``
    and ``execute(name, args)`` are the composed set's; every other attribute is read from and set
    on the provider."""

    def __init__(self, provider: Any) -> None:
        object.__setattr__(self, "_provider", provider)
        object.__setattr__(self, "_tools", loop_hooks.tool_set(
            provider, free=frozenset(), terminal=frozenset()))

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(object.__getattribute__(self, "_provider"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._provider, name, value)

    def tool_definitions(self) -> list[dict]:
        return self._tools.definitions()

    async def execute(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        tool = self._tools.get(name)
        if tool is None:
            return await self._provider.execute(name, arguments)
        return await tool.execute(arguments)


def with_report_tools(provider: Any) -> ReportComposed:
    """``provider`` as :class:`ReportComposed` (unchanged when it is one already)."""
    return provider if isinstance(provider, ReportComposed) else ReportComposed(provider)

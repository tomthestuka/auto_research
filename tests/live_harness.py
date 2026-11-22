"""The harness selector of the live blue and red cells (Phase 3 step 3; rulings R4, 2026-11-22).

A cell runs its role on whatever runtime ``AUTO_RESEARCH_HARNESS`` names (a package name: the
configured default when unset, ``auto_research``, ``claude-agent-sdk`` or ``openai-codex``), so each
existing cell covers each runtime with no new cell file::

    AUTO_RESEARCH_HARNESS=claude-agent-sdk pytest tests/test_live_blue_input_validator.py --live -s -k worker

The runtime is a model member's (``models.yaml`` ``harness:``), so the selector writes it onto the
member the cell seats, through the configuration pointer (``tests.seats.seated``): the cell's own
override when it has one, else the role's configured first member. Code under test resolves the
seat through its ordinary path (``units.runtime.driver_for``) and the launch's pairing check
(``check_coder_harness_supported``) holds as in production.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import get_args

from auto_research.models.types import HarnessName
from tests.seats import SeatOverride, configured_seat, seated

HARNESS_ENV = "AUTO_RESEARCH_HARNESS"


def selected_harness() -> str | None:
    """The runtime ``AUTO_RESEARCH_HARNESS`` names, or ``None`` when unset; any other value raises."""
    value = (os.environ.get(HARNESS_ENV) or "").strip()
    if not value:
        return None
    if value not in get_args(HarnessName):
        raise ValueError(f"{HARNESS_ENV} is one of {list(get_args(HarnessName))}, got {value!r}")
    return value


@contextmanager
def harnessed(role: str, member: SeatOverride | None = None) -> Iterator[Path | None]:
    """Run the block with ``role`` seated on ``member`` (the cell's override; ``None``: as configured)
    on the selected runtime. With no runtime selected and no override, the block runs on the
    configuration unchanged (yields ``None``); otherwise yields the configuration directory in use."""
    harness = selected_harness()
    if harness is None and member is None:
        yield None
        return
    seat = member or configured_seat(role)
    if harness is not None:
        seat = dataclasses.replace(seat, harness=None if harness == "auto_research" else harness)
    with seated(**{role: seat}) as folder:
        yield folder


__all__ = ["HARNESS_ENV", "harnessed", "selected_harness"]

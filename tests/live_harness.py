"""The harness selector of the live blue and red cells (Phase 3 step 3; rulings R4, 2026-11-22).

A cell runs its role on whatever runtime ``AUTO_RESEARCH_HARNESS`` names (a package name: the
configured default when unset, ``auto_research``, ``claude-agent-sdk`` or ``openai-codex``), so each
existing cell covers each runtime with no new cell file::

    AUTO_RESEARCH_HARNESS=claude-agent-sdk pytest tests/test_live_blue_input_validator.py --live -s -k worker

The runtime is a model member's (``models.yaml`` ``harness:``), so the selector writes it onto the
member the cell seats, through the configuration pointer (``tests.seats.seated``): the cell's own
override when it has one, else the role's first configured member whose provider pairs with the
runtime (``sandbox.coder.harness.HARNESS_ENDPOINTS``: ``claude-agent-sdk`` an Anthropic member,
``openai-codex`` an OpenAI one; ``auto_research`` the first member). A role with no such member
borrows one from the role ``AUTO_RESEARCH_HARNESS_SEAT`` names (e.g. ``analyst_worker`` for the
librarian on ``openai-codex``: the worker's OpenAI member, the librarian's tier); a member, borrowed or
given, that does not pair is refused here. Code under test resolves the seat through its ordinary
path (``units.runtime.driver_for``) and the launch's pairing check
(``check_coder_harness_supported``) holds as in production.

Used by: ``test_live_blue_input_validator`` (worker), ``test_live_blue_librarian``,
``test_live_blue_librarian_paths`` (and so ``test_live_red_librarian``), ``test_live_blue_reviewer``'s
reviewer-turn cells, ``test_live_red_worker`` and ``test_live_red_reviewer``.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import get_args

import yaml

from auto_research.models.types import HarnessName
from tests.seats import SeatOverride, configured_seat, seated

HARNESS_ENV = "AUTO_RESEARCH_HARNESS"
#: The configured role whose paired member a role with none borrows.
BORROW_ENV = "AUTO_RESEARCH_HARNESS_SEAT"
OWN = "auto_research"


def selected_harness() -> str | None:
    """The runtime ``AUTO_RESEARCH_HARNESS`` names, or ``None`` when unset; any other value raises."""
    value = (os.environ.get(HARNESS_ENV) or "").strip()
    if not value:
        return None
    if value not in get_args(HarnessName):
        raise ValueError(f"{HARNESS_ENV} is one of {list(get_args(HarnessName))}, got {value!r}")
    return value


def pairs(member: SeatOverride, harness: str) -> bool:
    """Whether ``member``'s provider runs on ``harness`` (our own runtime takes every provider)."""
    from auto_research.sandbox.coder.harness import HARNESS_ENDPOINTS

    return harness == OWN or (member.provider, harness) in HARNESS_ENDPOINTS


def _members(role: str) -> int:
    from auto_research.config_paths import models_yaml

    with models_yaml().open("r", encoding="utf-8") as stream:
        return len(((yaml.safe_load(stream) or {}).get("roles") or {})[role]["members"])


def paired_seat(role: str, harness: str) -> SeatOverride:
    """The first configured member of ``role`` that pairs with ``harness``; else the first of the role
    ``AUTO_RESEARCH_HARNESS_SEAT`` names; else a refusal naming both."""
    for source in filter(None, (role, (os.environ.get(BORROW_ENV) or "").strip())):
        for index in range(_members(source)):
            member = configured_seat(source, index)
            if pairs(member, harness):
                return member
    raise ValueError(f"no configured {role} member pairs with {harness}; set {BORROW_ENV}=<role> to borrow "
                     "that role's paired member")


@contextmanager
def harnessed(role: str, member: SeatOverride | None = None) -> Iterator[Path | None]:
    """Run the block with ``role`` seated on ``member`` (the cell's override; ``None``: as configured)
    on the selected runtime. With no runtime selected and no override, the block runs on the
    configuration unchanged (yields ``None``); otherwise yields the configuration directory in use."""
    harness = selected_harness()
    if harness is None and member is None:
        yield None
        return
    if harness is None:
        seat = member
    else:
        seat = member or paired_seat(role, harness)
        if not pairs(seat, harness):
            raise ValueError(f"{role} member {seat.provider}:{seat.model} does not pair with {harness}")
        seat = dataclasses.replace(seat, harness=None if harness == OWN else harness)
    print(f"\n[harness] {role} on {seat.provider}:{seat.model} under {harness or 'its configured runtime'}")
    with seated(**{role: seat}) as folder:
        yield folder


__all__ = ["BORROW_ENV", "HARNESS_ENV", "harnessed", "paired_seat", "pairs", "selected_harness"]

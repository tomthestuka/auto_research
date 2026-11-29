"""Coding-pipeline implementations made for the contract tests (``tests/test_pipeline_contract.py``).

``Conforming`` keeps the contract; each other class breaks exactly one item of the launch check
``pipeline_conformance`` (design K §9), so the check is seen refusing it with its reason. A test
registers one by replacing a row of ``sandbox.coder.harness.PIPELINES`` with
``"tests.pipeline_fixtures:<class>"``; none runs a model.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any

from auto_research.sandbox.coder.backend import (
    CodingPipeline,
    PipelineLaunch,
    PipelineProbe,
    PipelineServices,
)


class Conforming(CodingPipeline):
    """Every endpoint with the contract's signature, the message service only, a clean probe; it
    records what the host handed it."""

    services = frozenset({"message"})
    built: list[tuple[PipelineLaunch, PipelineServices]] = []

    def __init__(self) -> None:
        self.events: list[str] = []

    @classmethod
    def build(cls, launch: PipelineLaunch, services: PipelineServices) -> CodingPipeline:
        cls.built.append((launch, services))
        return cls()

    async def start(self, brief: str) -> str:
        self.events.append(f"start:{brief}")
        return "done"

    async def send(self, message: str) -> str:
        self.events.append(f"send:{message}")
        return "done"

    async def steer(self, message: str) -> bool:
        return False

    async def stop(self) -> None:
        self.events.append("stop")

    @classmethod
    async def probe(cls, member: Any, home: Path) -> PipelineProbe:
        process = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
        await process.wait()
        return PipelineProbe(name="claude-agent-sdk", version="1.0")


class MissingEndpoint(Conforming):
    """Item 1: ``steer`` left abstract."""

    steer = CodingPipeline.steer


class WrongSignature(Conforming):
    """Item 1: ``send`` takes a parameter the contract's does not."""

    async def send(self, message: str, urgent: bool) -> str:  # type: ignore[override]
        return "done"


class SyncStart(Conforming):
    """Item 1: ``start`` is not a coroutine."""

    def start(self, brief: str) -> str:  # type: ignore[override]
        return "done"


class TasklessStart(Conforming):
    """Item 1: ``start`` takes no task (the program would wait for its first ``send``)."""

    async def start(self) -> str:  # type: ignore[override]
        return "done"


class NotelessReopen(Conforming):
    """Item 1: ``reopen`` takes the task without the restored note."""

    async def reopen(self, brief: str) -> str:  # type: ignore[override]
        return await self.start(brief)


class NotAPipeline:
    """Item 1: the right method names on a class that does not subclass the contract's base."""

    services = frozenset({"message"})

    @classmethod
    def build(cls, launch: Any, services: Any) -> Any:
        return cls()


class NoServices(Conforming):
    """Item 2: declares no services (the contract's base holds only the annotation)."""

    services = None  # type: ignore[assignment]


class UnofferedService(Conforming):
    """Item 2: asks for a service the host does not offer."""

    services = frozenset({"message", "shell_root"})


class LeakyProbe(Conforming):
    """Item 4: its probe starts a process and returns without stopping it."""

    left: list[subprocess.Popen] = []

    @classmethod
    async def probe(cls, member: Any, home: Path) -> PipelineProbe:
        cls.left.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]))
        return PipelineProbe(name="claude-agent-sdk", version="1.0")


class FailingProbe(Conforming):
    """Item 4: its program does not start."""

    @classmethod
    async def probe(cls, member: Any, home: Path) -> PipelineProbe:
        raise RuntimeError("the program's binary is not in the jail")


class MisnamedProbe(Conforming):
    """Item 4: its probe reports a program other than the one it is registered as."""

    @classmethod
    async def probe(cls, member: Any, home: Path) -> PipelineProbe:
        return PipelineProbe(name="some-other-cli", version="1.0")

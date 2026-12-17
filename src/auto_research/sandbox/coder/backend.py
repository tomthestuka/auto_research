"""The coding-pipeline contract (CLAUDE.md §9.7 kind B; design K §4.1, row K9).

Kind B is an **untrusted agentic coding pipeline**: it proposes a change to a toolkit the runtime
owns, and its only product is the working tree it edited. Acceptance (our CI, the toolkit's CI, the
decorrelated co-lead) and landing (the commit and its receipt) stay outside every pipeline, as
``turn_end`` sits outside every agent. This module is the **definition** the host and every
implementation share; it imports no implementation (the DeepSeek harness's definition / provider /
consumer split):

* **definition** — :class:`CodingPipeline` (the endpoints), :class:`PipelineServices` (the host
  services an implementation may use), :class:`PipelineLaunch` (what the host binds at build),
  :class:`PipelineProbe` (what ``probe`` reports), and :func:`conformance_problems` (items 1 and 2 of
  the launch check ``pipeline_conformance``);
* **providers** — ``claude_sdk.ClaudeSdkBackend`` and ``codex_sdk.CodexBackend``, selected by the
  ``coder`` member's ``harness:`` (``harness.PIPELINES``, a configuration row);
* **consumer** — ``merge_flow.AuthoringSession``, which drives one instance through the endpoints.

The endpoints:

* ``build(launch, services)`` — construct an instance over one working tree and the host services;
  nothing starts yet. Tree and services stay bound for the instance's life.
* ``start(brief)`` — bring the program up on its task and run that first turn: ``brief`` is the
  task (the ToolSpec brief and the structure context), as most coding-agent CLIs take their task at
  launch; returns the turn's text like ``send``. A program that cannot be brought up raises
  :class:`PipelineStartFailed` (an infrastructure fault, never the coder's), so the host can tell it
  from a turn that failed.
* ``send(message)`` — one later turn: send, drain, return the program's text.
* ``steer(message)`` — say something inside the turn in flight; ``False`` when none is.
* ``stop()`` — dispose of everything the instance started (its process, its servers); idempotent,
  and tolerant of an instance that never started. A stop that raised keeps what it could not
  dispose of, so a later ``stop`` retries it.
* ``reopen(brief, restored_note)`` — a fresh program on the same tree, started on the task plus the
  restored note (ruling 7: reopen from the last submission; the note says what the tree already holds
  and the feedback it last earned). The base's ``stop`` then ``start`` on the brief followed by the
  note serves every implementation; one with a cheaper path overrides it.
* ``probe(member, home)`` — start the program in its jail with no model call, report its name and
  version, stop. The host checks that nothing it started is left running.
* **events and spend** — not a method but an obligation: while a turn runs, record under the
  harness-independent ``coder.*`` event names (:mod:`auto_research.sandbox.coder.events`), so a run
  reads the same whichever pipeline wrote the code; book the turn's spend on the run's cost meter
  (dollars in one case, token counts in the other: converting is the implementation's job). The
  figures are accounting, never evidence.

The host refuses to build an implementation that asks for a service it does not offer, and hands
each instance only the services it declared (:meth:`PipelineServices.granted`).
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, ClassVar

#: The host services, by name: ``message`` (the coder's ``message`` tool to the unit that briefed it),
#: ``ask_human`` (the same tool's ``human`` address), ``run_ci`` (our CI pipeline on its tree, at no
#: cost to its submissions), ``env_tools`` (candidate environments: solve, pin, activate).
HOST_SERVICES: frozenset[str] = frozenset({"message", "ask_human", "run_ci", "env_tools"})


@dataclass(frozen=True)
class PipelineServices:
    """What the host offers one session; ``None`` where this session has no such service (a session
    with no artifacts folder has no candidate environments)."""

    #: ``message``: a text to the unit that briefed the pipeline; returns its answer.
    message: Callable[[str], Awaitable[str]] | None = None
    #: ``ask_human``: a text to the run's human channel; returns the answer.
    ask_human: Callable[[str], Awaitable[str]] | None = None
    #: ``run_ci``: our CI pipeline on the pipeline's tree; returns each job's status.
    run_ci: Callable[[], Awaitable[str]] | None = None
    #: ``env_tools``: an ``env_tools.CandidateEnvs`` for this attempt.
    env_tools: Any | None = None

    def granted(self, declared: frozenset[str]) -> PipelineServices:
        """These services cut to the ones ``declared``; raises ``ValueError`` naming any declared
        service the host does not offer (:data:`HOST_SERVICES`)."""
        unknown = sorted(set(declared) - HOST_SERVICES)
        if unknown:
            raise ValueError(
                f"it asks for the service(s) {', '.join(unknown)}, which the host does not offer "
                f"(offered: {', '.join(sorted(HOST_SERVICES))})")
        return replace(self, **{f.name: None for f in fields(self) if f.name not in declared})


@dataclass(frozen=True)
class PipelineLaunch:
    """What the host binds when it builds an instance."""

    #: The ``coder`` member (``models.types.RoleModelConfig``): model, provider, endpoint, key variable.
    member: Any
    #: The working tree the pipeline edits: its only product.
    tree: Path
    #: The session's artifacts folder, outside the tree: launchers and private folders go here.
    home: Path
    #: The coder's role prompt (``prompts/coder.md``).
    system_prompt: str
    #: The cap on the program's own turns per ``send``, for a program that takes one.
    max_turns: int
    #: The run monitor the ``coder.*`` events go to.
    monitor: Any | None
    #: ``(home, private_at) -> environment``: the toolkit's default environment as the analyst shell
    #: and the CI start it, its derived paths rewritten onto the jail ``home`` the program runs in,
    #: private folders under ``private_at`` when given (``merge_flow._author_env``).
    author_env: Callable[..., dict[str, str] | None]
    #: Where the host would place the program's private folders: the artifacts folder, or ``None``
    #: when that lies inside the toolkit. An implementation passes it to ``author_env`` or places
    #: them in its own jail home instead (the Codex instance does).
    private_at: Path | None = None
    #: A factory for the program's client, where an implementation takes one (the Claude SDK's
    #: ``ClaudeSDKClient``; the seam a test scripts where a model would be called).
    client_factory: Callable[..., Any] | None = None


@dataclass(frozen=True)
class PipelineProbe:
    """What ``probe`` reports: the program it started and that program's version."""

    name: str
    version: str


class PipelineStartFailed(RuntimeError):
    """``start`` or ``reopen`` could not bring the program up, so its first turn never ran: an
    infrastructure fault, not the coder's work and not the holder's. Implementations raise it from
    their bring-up (raised from the cause); a turn that ran and failed returns its marked text instead."""


class CodingPipeline(ABC):
    """One coding pipeline over one working tree; see the module docstring for the endpoints.

    Every subclass declares ``services``: the host services it uses, a subset of
    :data:`HOST_SERVICES`."""

    #: The host services this implementation uses (declared by every implementation).
    services: ClassVar[frozenset[str]]

    @classmethod
    @abstractmethod
    def build(cls, launch: PipelineLaunch, services: PipelineServices) -> CodingPipeline:
        """An instance over ``launch.tree`` using ``services`` (only the declared ones); nothing
        starts until :meth:`start`."""

    @abstractmethod
    async def start(self, brief: str) -> str:
        """Bring the program up on ``brief`` (its task) and run that first turn, as :meth:`send`
        runs one: record its events and spend, return the program's text. Raises
        :class:`PipelineStartFailed` when the program cannot be brought up."""

    @abstractmethod
    async def send(self, message: str) -> str:
        """One turn: send ``message``, record its events and spend, return the program's text. A
        failed turn returns text marked ``[harness error]``, never an empty reply."""

    @abstractmethod
    async def steer(self, message: str) -> bool:
        """Say ``message`` inside the turn in flight; ``False`` when no turn is in flight.

        The holder↔coder channel is symmetric: the coder reaches its holder at the holder's next
        safe point, and the holder reaches the coder inside the turn it is already running, so an
        answer to the coder's own question lands without starting a new turn."""

    async def interrupt(self) -> None:
        """End the turn in flight inside the program, so it makes no further model request (the run's
        stop, ``AuthoringSession.halt``); nothing when no turn is in flight or the program offers no
        interrupt (this default). The program stays up: :meth:`stop` disposes of it. A failure raises.
        An implementation reads the turn in flight before its first await: the caller
        (``AuthoringSession.halt``) starts it eagerly, so that read runs inside ``halt``, before the
        drive's cancel can clear the turn."""

    @abstractmethod
    async def stop(self) -> None:
        """Dispose of everything this instance started. Called from a ``finally`` and from
        interrupt cleanup, so it tolerates an instance that never started and a second call."""

    async def reopen(self, brief: str, restored_note: str) -> str:
        """A fresh program on the same tree, on ``brief`` plus ``restored_note`` (what the tree
        already holds and the feedback it last earned): :meth:`stop`, then :meth:`start` on the brief
        followed by the note. Returns the first turn's text; raises :class:`PipelineStartFailed` as
        :meth:`start` does."""
        await self.stop()
        return await self.start(f"{brief}\n\n{restored_note}")

    @classmethod
    @abstractmethod
    async def probe(cls, member: Any, home: Path) -> PipelineProbe:
        """Start the program ``member`` selects in its jail with no model call, report its name and
        version, and stop it; files go under ``home``."""


async def bring_up(owner: Any, coroutine: Awaitable[Any], *, program: str) -> None:
    """Run an implementation's bring-up ``coroutine`` as its own task, kept on ``owner._starting``
    and shielded from a cancel of the caller, so a stop landing during a start (a /stop, the
    session's close) can wait for it and close what it built (:func:`settle_bring_up`); raises
    :class:`PipelineStartFailed` naming ``program`` when it fails."""
    import asyncio

    owner._starting = asyncio.ensure_future(coroutine)
    try:
        await asyncio.shield(owner._starting)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the program never came up: the host's fault class
        raise PipelineStartFailed(f"the {program} did not start: {type(exc).__name__}: {exc}") from exc


async def settle_bring_up(owner: Any) -> None:
    """Wait for a bring-up still in flight on ``owner`` (:func:`bring_up`), whatever its outcome, so
    ``stop`` closes what it built; nothing when none runs."""
    import asyncio

    starting = getattr(owner, "_starting", None)
    if starting is not None and not starting.done():
        await asyncio.wait({starting})
    if starting is not None and starting.done() and not starting.cancelled():
        starting.exception()  # its failure was the start's to report; retrieved here


async def run_version(argv: list[str], *, env: dict[str, str], timeout: float = 60) -> str:
    """Run a program's version command (``argv``, already wrapped in its jail) with exactly ``env``
    and return the first line it prints; raises when it fails or outlives ``timeout`` (then killed
    and reaped). The shared body of the implementations' ``probe``."""
    import asyncio

    process = await asyncio.create_subprocess_exec(
        *argv, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    text = out.decode(errors="replace").strip()
    if process.returncode != 0 or not text:
        detail = err.decode(errors="replace").strip().splitlines()
        raise RuntimeError(f"`{' '.join(argv[-2:])}` exited {process.returncode}"
                           + (f": {detail[-1]}" if detail else ""))
    return text.splitlines()[0]


#: The endpoints whose signatures every implementation keeps (``conformance_problems``).
ENDPOINTS: tuple[str, ...] = ("build", "start", "send", "steer", "stop", "reopen", "probe")


def _shape(owner: type, name: str) -> tuple[str, bool, list[tuple[str, Any, Any]]]:
    """An endpoint's kind (classmethod or method), whether it is a coroutine, and its parameters
    (name, kind, default); annotations are not compared (Python does not enforce them)."""
    raw = inspect.getattr_static(owner, name)
    kind = "classmethod" if isinstance(raw, classmethod) else "staticmethod" if isinstance(raw, staticmethod) \
        else "method"
    function = getattr(owner, name)
    params = [(p.name, p.kind, p.default) for p in inspect.signature(function).parameters.values()]
    return kind, inspect.iscoroutinefunction(function), params


def _spelled(name: str, shape: tuple[str, bool, list[tuple[str, Any, Any]]]) -> str:
    kind, coroutine, params = shape
    args = ", ".join(n if d is inspect.Parameter.empty else f"{n}={d!r}" for n, _, d in params)
    return f"{'async ' if coroutine else ''}{kind} {name}({args})"


def conformance_problems(implementation: Any) -> list[str]:
    """What keeps ``implementation`` from conforming to the contract (items 1 and 2 of the launch
    check ``pipeline_conformance``), each problem naming the endpoint or service; ``[]`` when it
    conforms: a subclass of :class:`CodingPipeline` with every endpoint implemented, each with the
    contract's kind, coroutine-ness and parameters, declaring ``services`` as a frozenset of
    service names the host offers."""
    if not (isinstance(implementation, type) and issubclass(implementation, CodingPipeline)):
        return [f"{implementation!r} is not a subclass of the contract's base, CodingPipeline"]
    problems: list[str] = []
    left = sorted(getattr(implementation, "__abstractmethods__", ()))
    if left:
        problems.append(f"it leaves the endpoint(s) {', '.join(left)} unimplemented")
    for name in ENDPOINTS:
        if name in left:
            continue
        theirs, ours = _shape(implementation, name), _shape(CodingPipeline, name)
        if theirs != ours:
            problems.append(f"its endpoint {_spelled(name, theirs)} differs from the contract's "
                            f"{_spelled(name, ours)}")
    declared = getattr(implementation, "services", None)
    if not isinstance(declared, frozenset) or not all(isinstance(s, str) for s in declared):
        problems.append("it declares no host services: set `services` to a frozenset of the services "
                        f"it uses, from {', '.join(sorted(HOST_SERVICES))}")
    else:
        try:
            PipelineServices().granted(declared)
        except ValueError as exc:
            problems.append(str(exc))
    return problems

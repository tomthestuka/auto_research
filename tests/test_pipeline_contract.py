"""The coding-pipeline contract (design K §4.1, §9; row K9), over every registered implementation.

Each implementation ``sandbox.coder.harness.PIPELINES`` registers is built by the host's own path
(``merge_flow._build_backend``) and driven through the contract's endpoints: start (on its task),
send, steer, stop, reopen (on the task and the restored note), with its events and spend. Only the vendor program is scripted (the Claude SDK's
client through the session's client seam, the Codex app-server client by its class), since it lies
outside the code under test and would call a model. The launch check ``pipeline_conformance`` is
driven through its production function: it passes both implementations (the probe cells start the
real programs in their jails, so they are ``slow``) and refuses each deliberately non-conforming
fixture (``tests/pipeline_fixtures.py``) with its reason.
"""

from __future__ import annotations

import asyncio
import queue
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from auto_research.models.types import RoleModelConfig
from auto_research.sandbox.coder import harness
from auto_research.sandbox.coder.backend import (
    HOST_SERVICES,
    CodingPipeline,
    PipelineProbe,
    PipelineStartFailed,
    conformance_problems,
)
from auto_research.toolkit_contract import pipeline_toolkit
from tests.seats import seat, seated

REGISTERED = sorted(harness.PIPELINES)
TEXT = "the change is in the tree"

#: A coder member selecting each registered pipeline (a native pairing, no key variable named).
MEMBERS: dict[str, RoleModelConfig] = {
    "claude-agent-sdk": RoleModelConfig(name="claude_coder", provider="anthropic",
                                        model="claude-sonnet-5", harness="claude-agent-sdk"),
    "openai-codex": RoleModelConfig(name="codex_coder", provider="openai", model="gpt-5.6-terra",
                                    harness="openai-codex"),
}


class _Program:
    """The vendor program, scripted: a turn answers :data:`TEXT` once ``release`` is set, and
    reports its spend."""

    def __init__(self) -> None:
        self.starts = 0
        self.stops = 0
        self.sent: list[str] = []
        self.steered: list[str] = []
        self.release = threading.Event()
        self.configs: list[Any] = []
        #: The vendor's error text for a failed turn (no reply text then); ``None`` for a turn that works.
        self.fail: str | None = None
        #: Why the program does not come up (its bring-up raises this); ``None`` when it does.
        self.refuse_start: str | None = None
        #: Set to hold the program's bring-up until released (a stop landing during a start).
        self.hold_start: threading.Event | None = None
        #: The bring-up and close, in the order they happened.
        self.log: list[str] = []

    def bring_up(self) -> None:
        """The program coming up: held while :attr:`hold_start` is unset, then counted."""
        if self.refuse_start is not None:
            raise OSError(self.refuse_start)
        self.log.append("starting")
        if self.hold_start is not None:
            self.hold_start.wait(10)
        self.starts += 1
        self.log.append("started")


class _ClaudeClient:
    """``ClaudeSDKClient``'s four methods over a :class:`_Program`."""

    def __init__(self, program: _Program, options: Any) -> None:
        self.program = program
        program.configs.append(options)
        self.in_turn = False

    async def connect(self) -> None:
        await asyncio.to_thread(self.program.bring_up)

    async def query(self, message: str) -> None:
        if self.in_turn:
            self.program.steered.append(message)
        else:
            self.in_turn = True
            self.program.sent.append(message)

    async def receive_response(self):
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

        while not self.program.release.is_set():
            await asyncio.sleep(0.005)
        failure = self.program.fail
        if failure is None:
            yield AssistantMessage(content=[TextBlock(text=TEXT)], model="m")
        self.in_turn = False
        yield ResultMessage(subtype="error_during_execution" if failure else "success", duration_ms=1,
                            duration_api_ms=1, is_error=failure is not None, num_turns=1,
                            session_id=f"s{self.program.starts}", result=failure,
                            total_cost_usd=0.25 * len(self.program.sent))

    async def disconnect(self) -> None:
        self.program.stops += 1
        self.program.log.append("stopped")


class _CodexClient:
    """The ``openai_codex.client.CodexClient`` methods the backend calls, over a :class:`_Program`."""

    def __init__(self, program: _Program, config: Any) -> None:
        self.program = program
        program.configs.append(config)
        self.turns: dict[str, queue.Queue] = {}

    def start(self) -> None:
        self.program.bring_up()

    def initialize(self) -> None:
        return None

    def account_login_start(self, _params: Any) -> Any:
        return SimpleNamespace(login_id="l1")

    def thread_start(self, _params: Any) -> Any:
        return SimpleNamespace(thread=SimpleNamespace(id=f"thread-{self.program.starts}"))

    def turn_start(self, _thread_id: str, message: str) -> Any:
        self.program.sent.append(message)
        return SimpleNamespace(turn=SimpleNamespace(id=f"turn-{len(self.program.sent)}"))

    def register_turn_notifications(self, turn_id: str) -> None:
        notes: queue.Queue = queue.Queue()
        self.turns[turn_id] = notes

        def feed() -> None:
            self.program.release.wait()
            failure = self.program.fail
            if failure is None:
                notes.put(SimpleNamespace(method="item/completed", payload=SimpleNamespace(
                    item=SimpleNamespace(type="agentMessage", text=TEXT))))
            notes.put(SimpleNamespace(method="thread/tokenUsage/updated", payload=SimpleNamespace(
                token_usage=SimpleNamespace(last=SimpleNamespace(
                    input_tokens=1000, cached_input_tokens=0, output_tokens=100)))))
            notes.put(SimpleNamespace(method="turn/completed", payload=SimpleNamespace(
                turn=SimpleNamespace(status="failed" if failure else "completed", error=failure))))

        threading.Thread(target=feed, daemon=True).start()

    def next_turn_notification(self, turn_id: str) -> Any:
        note = self.turns[turn_id].get()
        if isinstance(note, BaseException):
            raise note
        return note

    def unregister_turn_notifications(self, turn_id: str) -> None:
        self.turns.pop(turn_id, None)

    def turn_steer(self, _thread_id: str, _turn_id: str, message: str) -> None:
        self.program.steered.append(message)

    def close(self) -> None:
        self.program.stops += 1
        self.program.log.append("stopped")
        for notes in self.turns.values():
            notes.put(RuntimeError("closed"))


def _script_claude(monkeypatch: Any, program: _Program) -> dict[str, Any]:
    return {"sdk_client_factory": lambda options: _ClaudeClient(program, options)}


def _script_codex(monkeypatch: Any, program: _Program) -> dict[str, Any]:
    import openai_codex.client

    monkeypatch.setattr(openai_codex.client, "CodexClient",
                        lambda config, approval_handler: _CodexClient(program, config))
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    return {"sdk_client_factory": lambda options: pytest.fail("the Codex instance builds its own client")}


async def _claude_services_wired(program: _Program) -> bool:
    """The in-process escalation server is among the options the latest client was built with."""
    return "escalation" in program.configs[-1].mcp_servers


async def _codex_services_wired(program: _Program) -> bool:
    """The escalation endpoint the latest app-server was pointed at answers (401 without the token)."""
    import json
    import urllib.error
    import urllib.request

    prefix = "mcp_servers.escalation.url="
    urls = [json.loads(o[len(prefix):]) for o in program.configs[-1].config_overrides if o.startswith(prefix)]
    if not urls:
        return False

    def answer() -> int:
        try:
            with urllib.request.urlopen(urls[0], timeout=5) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code
        except OSError:
            return 0

    return await asyncio.to_thread(answer) == 401


#: How each registered implementation's vendor program is scripted, and how to see, while it runs,
#: that the host's services reach the program it started.
PROGRAMS: dict[str, tuple[Callable[[Any, _Program], dict[str, Any]], Callable[[_Program], Any]]] = {
    "claude-agent-sdk": (_script_claude, _claude_services_wired),
    "openai-codex": (_script_codex, _codex_services_wired),
}


class _Monitor:
    def __init__(self) -> None:
        self.events: list[str] = []

    async def record(self, team: str, event: str, **_kw: Any) -> None:
        self.events.append(event)


async def _ask(text: str) -> str:
    return "noted"


async def _ci() -> str:
    return "Your change's tests pass"


def _build(runtime: str, monkeypatch: Any, tmp_path: Path, monitor: Any = None,
           member: RoleModelConfig | None = None) -> tuple[CodingPipeline, _Program]:
    """The host's own build (``merge_flow._build_backend``) of ``runtime``'s implementation over a
    scratch tree, its vendor program scripted."""
    from auto_research.sandbox import merge_flow

    program = _Program()
    script, _ = PROGRAMS[runtime]
    tree = tmp_path / "tree"
    tree.mkdir(exist_ok=True)
    pipeline = merge_flow._build_backend(
        member=member or MEMBERS[runtime], worktree=tree, toolkit_root=tree,
        worktree_base=tmp_path / "authoring", system_prompt="the coder's prompt", ask_lead=_ask,
        ask_human=_ask, max_turns=5, monitor=monitor, ci_run=_ci, target=pipeline_toolkit(),
        **script(monkeypatch, program),
    )
    return pipeline, program


def _other_tasks() -> set[asyncio.Task]:
    current = asyncio.current_task()
    return {task for task in asyncio.all_tasks() if task is not current and not task.done()}


# --------------------------------------------------------------------- every registered pipeline


def test_every_registered_pipeline_has_its_program_scripted_here():
    """A pipeline lands only with this suite green, so each registered one has its program here."""
    assert set(PROGRAMS) == set(harness.PIPELINES) == set(MEMBERS)


@pytest.mark.parametrize("runtime", REGISTERED)
def test_a_registered_pipeline_conforms_to_the_contract(runtime):
    implementation = harness.pipeline_class(runtime)
    assert conformance_problems(implementation) == []
    assert implementation.services <= HOST_SERVICES


@pytest.mark.parametrize("runtime", REGISTERED)
def test_a_pipeline_takes_a_turn_records_it_and_books_its_spend(runtime, monkeypatch, tmp_path):
    from auto_research.observability.costs import install_cost_meter

    monitor = _Monitor()
    pipeline, program = _build(runtime, monkeypatch, tmp_path, monitor)
    assert isinstance(pipeline, CodingPipeline)
    assert program.starts == 0, "build starts nothing"

    async def scenario() -> tuple[str, str, int]:
        meter = install_cost_meter(run_id="contract")
        program.release.set()
        first = await pipeline.start("write the tool")  # the task, taken at launch
        try:
            return first, await pipeline.send("now its tests"), meter.calls
        finally:
            await pipeline.stop()

    first, reply, booked = asyncio.run(scenario())
    assert first == reply == TEXT
    assert program.sent == ["write the tool", "now its tests"] and program.starts == 1
    assert "coder.text" in monitor.events and "coder.turn_end" in monitor.events
    assert booked >= 2, "the turns' spend never reached the run's cost meter"


@pytest.mark.parametrize("runtime", REGISTERED)
def test_a_failed_turn_reads_as_a_harness_error_never_as_an_empty_reply(runtime, monkeypatch, tmp_path):
    monitor = _Monitor()
    pipeline, program = _build(runtime, monkeypatch, tmp_path, monitor)
    program.fail = "Credit balance is too low"

    async def scenario() -> tuple[str, str]:
        program.release.set()
        try:
            return await pipeline.start("write the tool"), await pipeline.send("again")
        finally:
            await pipeline.stop()

    first, reply = asyncio.run(scenario())
    for text in (first, reply):  # the first turn (at start) and a later one alike
        assert "[harness error]" in text and "Credit balance is too low" in text
    assert "coder.turn_end" in monitor.events


@pytest.mark.parametrize("runtime", REGISTERED)
def test_a_program_that_does_not_come_up_raises_start_failed_and_runs_no_turn(runtime, monkeypatch, tmp_path):
    """A bring-up that fails is told apart from a failed turn: ``start`` (and ``reopen``) raise
    ``PipelineStartFailed`` naming the cause, no turn reaches the program, and ``stop`` still works."""
    pipeline, program = _build(runtime, monkeypatch, tmp_path)
    program.refuse_start = "the binary is not in the jail"
    program.release.set()

    async def scenario() -> list[str]:
        said = []
        for attempt in (lambda: pipeline.start("write the tool"),
                        lambda: pipeline.reopen("write the tool", "## Restored prior work")):
            with pytest.raises(PipelineStartFailed) as failed:
                await attempt()
            said.append(str(failed.value))
        await pipeline.stop()
        return said

    said = asyncio.run(scenario())
    assert all("did not start" in text and "the binary is not in the jail" in text for text in said), said
    assert program.sent == [] and program.starts == 0


@pytest.mark.parametrize("runtime", REGISTERED)
def test_a_stop_during_a_start_waits_for_it_and_closes_what_it_built(runtime, monkeypatch, tmp_path):
    """A stop (a /stop, the session's close) landing while the program is coming up, its start
    cancelled: the stop waits for the bring-up in flight, then closes the program it brought up, so
    no program outlives the session; no turn reaches it."""
    pipeline, program = _build(runtime, monkeypatch, tmp_path)
    program.hold_start = threading.Event()

    async def scenario() -> bool:
        start = asyncio.create_task(pipeline.start("write the tool"))
        for _ in range(400):
            if "starting" in program.log:
                break
            await asyncio.sleep(0.005)
        start.cancel()
        stopping = asyncio.create_task(pipeline.stop())
        await asyncio.sleep(0.05)
        waited = not stopping.done()
        program.hold_start.set()
        await stopping
        with pytest.raises(asyncio.CancelledError):
            await start
        return waited

    assert asyncio.run(scenario()), "the stop did not wait for the start in flight"
    assert program.log[:2] == ["starting", "started"] and "stopped" in program.log[2:], program.log
    assert program.sent == []


@pytest.mark.parametrize("runtime", REGISTERED)
def test_a_steer_reaches_only_the_turn_in_flight(runtime, monkeypatch, tmp_path):
    pipeline, program = _build(runtime, monkeypatch, tmp_path)

    async def scenario() -> tuple[bool, bool, bool, str]:
        try:
            before = await pipeline.steer("too early")
            turn = asyncio.create_task(pipeline.start("first"))  # the first turn runs at start
            for _ in range(400):
                if program.sent:
                    break
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.02)
            during = await pipeline.steer("change course")
            program.release.set()
            reply = await turn
            after = await pipeline.steer("too late")
            return before, during, after, reply
        finally:
            await pipeline.stop()

    before, during, after, reply = asyncio.run(scenario())
    assert (before, during, after) == (False, True, False)
    assert program.steered == ["change course"] and program.sent == ["first"]
    assert reply == TEXT


@pytest.mark.parametrize("runtime", REGISTERED)
def test_stop_disposes_everything_the_pipeline_started(runtime, monkeypatch, tmp_path):
    pipeline, program = _build(runtime, monkeypatch, tmp_path)

    async def scenario() -> set[asyncio.Task]:
        await pipeline.stop()  # an instance that never started
        before = _other_tasks()
        program.release.set()
        await pipeline.start("go")
        await pipeline.send("and on")
        await pipeline.stop()
        await pipeline.stop()  # a second stop
        await asyncio.sleep(0)
        return _other_tasks() - before

    left = asyncio.run(scenario())
    assert program.stops >= 1 and program.starts == 1
    assert not left, f"tasks the pipeline started outlived its stop: {left}"


@pytest.mark.parametrize("runtime", REGISTERED)
def test_reopen_brings_up_a_fresh_program_with_the_services_wired(runtime, monkeypatch, tmp_path):
    pipeline, program = _build(runtime, monkeypatch, tmp_path)
    _, services_wired = PROGRAMS[runtime]

    async def scenario() -> tuple[bool, str, bool]:
        program.release.set()
        await pipeline.start("first")
        first = await services_wired(program)
        try:
            reply = await pipeline.reopen("the brief", "## Restored prior work")
            return first, reply, await services_wired(program)
        finally:
            await pipeline.stop()

    first, reply, again = asyncio.run(scenario())
    assert reply == TEXT
    assert program.starts == 2 and program.stops >= 2
    # The reopened program takes the task and the restored note together, at its launch.
    assert program.sent == ["first", "the brief\n\n## Restored prior work"]
    assert first, "the started program never reached the host's services"
    assert again, "the reopened program lost the host's services"


# --------------------------------------------------------------------- the host's services


def test_the_host_hands_an_instance_only_the_services_it_declared(monkeypatch, tmp_path):
    from tests import pipeline_fixtures

    monkeypatch.setitem(harness.PIPELINES, "claude-agent-sdk", "tests.pipeline_fixtures:Conforming")
    pipeline_fixtures.Conforming.built.clear()
    pipeline, _ = _build("claude-agent-sdk", monkeypatch, tmp_path)
    assert isinstance(pipeline, pipeline_fixtures.Conforming)
    launch, services = pipeline_fixtures.Conforming.built[-1]
    assert services.message is _ask
    assert services.ask_human is None and services.run_ci is None and services.env_tools is None
    assert launch.tree == tmp_path / "tree" and launch.system_prompt == "the coder's prompt"


@pytest.mark.parametrize("fixture,reason", [
    ("UnofferedService", "shell_root, which the host does not offer"),
    ("MissingEndpoint", "leaves the endpoint(s) steer unimplemented"),
])
def test_the_host_refuses_to_build_a_pipeline_that_does_not_conform(fixture, reason, monkeypatch,
                                                                      tmp_path):
    monkeypatch.setitem(harness.PIPELINES, "claude-agent-sdk", f"tests.pipeline_fixtures:{fixture}")
    with pytest.raises(ValueError, match=rf"does not conform to the contract: .*{re.escape(reason)}"):
        _build("claude-agent-sdk", monkeypatch, tmp_path)


# --------------------------------------------------------------------- the launch check


def test_pipeline_conformance_is_a_launch_check():
    from auto_research.preflight import build_default_preflight

    names = build_default_preflight().names()
    assert "pipeline_conformance" in names
    assert names.index("os_jail_available") < names.index("pipeline_conformance")


def _coder(runtime: str = "claude-agent-sdk", **extra: Any) -> Any:
    member = MEMBERS[runtime]
    return seat(member.provider, member.model, harness=member.harness, **extra)


def _conformance() -> str:
    """The launch check's refusal ("" when it passes)."""
    try:
        asyncio.run(harness.check_pipeline_conformance())
    except ValueError as exc:
        return str(exc)
    return ""


def test_the_check_passes_a_conforming_pipeline_whose_probe_is_clean(monkeypatch):
    monkeypatch.setitem(harness.PIPELINES, "claude-agent-sdk", "tests.pipeline_fixtures:Conforming")
    with seated(coder=_coder()):
        assert _conformance() == ""


@pytest.mark.parametrize("fixture,reason", [
    ("NotAPipeline", r"is not a subclass of the contract's base, CodingPipeline"),
    ("MissingEndpoint", r"it leaves the endpoint\(s\) steer unimplemented"),
    ("WrongSignature", r"its endpoint async method send\(self, message, urgent\) differs from the "
                       r"contract's async method send\(self, message\)"),
    ("SyncStart", r"its endpoint method start\(self, brief\) differs from the contract's async method "
                  r"start\(self, brief\)"),
    ("TasklessStart", r"its endpoint async method start\(self\) differs from the contract's async method "
                      r"start\(self, brief\)"),
    ("NotelessReopen", r"its endpoint async method reopen\(self, brief\) differs from the contract's async "
                       r"method reopen\(self, brief, restored_note\)"),
    ("NoServices", r"it declares no host services"),
    ("UnofferedService", r"asks for the service\(s\) shell_root, which the host does not offer"),
    ("FailingProbe", r"its probe failed: RuntimeError: the program's binary is not in the jail"),
    ("MisnamedProbe", r"its probe reports the program 'some-other-cli'; it is registered as "
                      r"'claude-agent-sdk'"),
])
def test_the_check_refuses_each_non_conforming_pipeline_with_its_reason(fixture, reason, monkeypatch):
    monkeypatch.setitem(harness.PIPELINES, "claude-agent-sdk", f"tests.pipeline_fixtures:{fixture}")
    with seated(coder=_coder()):
        refusal = _conformance()
    assert re.match(rf"coder member '[^']+' \(tests\.pipeline_fixtures:{fixture}\): ", refusal), refusal
    assert re.search(reason, refusal), refusal


def test_the_check_refuses_a_probe_that_leaves_a_process_running_and_ends_it(monkeypatch):
    from tests.pipeline_fixtures import LeakyProbe

    monkeypatch.setitem(harness.PIPELINES, "claude-agent-sdk", "tests.pipeline_fixtures:LeakyProbe")
    LeakyProbe.left.clear()
    with seated(coder=_coder()):
        refusal = _conformance()
    (leaked,) = LeakyProbe.left
    assert f"its probe left running: pid {leaked.pid} (" in refusal and "time.sleep(60)" in refusal
    assert leaked.wait(timeout=10) != 0, "the check ends the process it found"


def test_the_check_refuses_an_illegal_pairing_and_an_unset_key(monkeypatch):
    monkeypatch.setitem(harness.PIPELINES, "claude-agent-sdk", "tests.pipeline_fixtures:Conforming")
    with seated(coder=seat("openai", "gpt-5.6-terra", harness="claude-agent-sdk")):
        assert "the coder pairing openai+claude-agent-sdk does not exist" in _conformance()
    monkeypatch.delenv("AR_TEST_CODER_KEY", raising=False)
    with seated(coder=_coder(key_env="AR_TEST_CODER_KEY")):
        assert "authenticates from $AR_TEST_CODER_KEY, which is unset" in _conformance()
    monkeypatch.setenv("AR_TEST_CODER_KEY", "set")
    with seated(coder=_coder(key_env="AR_TEST_CODER_KEY")):
        assert _conformance() == ""


def test_the_check_refuses_a_runtime_no_pipeline_is_registered_as(monkeypatch):
    monkeypatch.delitem(harness.PIPELINES, "claude-agent-sdk")
    with seated(coder=_coder()):
        assert "no coding pipeline is registered as 'claude-agent-sdk'" in _conformance()


# --------------------------------------------------------------------- the real programs (jailed)


@pytest.mark.slow
@pytest.mark.parametrize("runtime", REGISTERED)
def test_a_registered_pipeline_passes_the_launch_check_with_its_real_probe(runtime, tmp_path):
    """The real program starts in its jail, reports its version, and leaves nothing running."""
    implementation = harness.pipeline_class(runtime)
    report = asyncio.run(implementation.probe(MEMBERS[runtime], tmp_path))
    assert isinstance(report, PipelineProbe) and report.name == runtime and report.version.strip()
    with seated(coder=_coder(runtime)):
        assert _conformance() == ""

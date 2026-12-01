"""D1 — a provider error that retry cannot fix ends ONE unit's turn, never the run (§9.3.8).

Every worker here is a real ``AnalystAgent`` over the real ``ModelHandle.call`` →
``call_with_transient_retry`` → ``_react_loop`` path; only the provider adapter (the network) is
faked, and it raises the vendor SDK's own exception classes. The lead is a recording stand-in for
``run_cycle`` (the lead's loop is outside the code under test), holding a real ``RunControl`` so
the inbox notice is the production one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime

import anthropic
import httpx
import pytest
from google.genai import errors as genai_errors

import auto_research.models.retry as retry_mod
from tests.briefs import filed
from auto_research.agents.react import TURN_END_TOOL, ReadOnlyToolProvider
from auto_research.agents.roles import (
    AnalystAgent,
    AnalystAgent,
    ModelCallFailed,
    ReactBudgetExhausted,
)
from auto_research.env import ProviderRetryPolicy
from auto_research.models.types import ModelHandle, ModelResponse, RoleModelConfig, ToolCall
from auto_research.monitor import RunMonitor
from auto_research.run_control import RunControl
from auto_research.schemas import AnalysisTask, AnalystReport, ResearchRequest
from tests.test_sandbox import _FakeRegistry, _FakeSandbox
from tests.seats import no_call_lead

_REQUEST = httpx.Request("POST", "https://api.anthropic.test/v1/messages")


def _too_long() -> anthropic.BadRequestError:
    """The exact error that ended run 32814459 (Anthropic 400, prompt over the window)."""
    body = {
        "type": "error",
        "error": {
            "type": "invalid_request_error",
            "message": "prompt is too long: 1005375 tokens > 1000000 maximum",
        },
    }
    return anthropic.BadRequestError(
        "Error code: 400 - prompt is too long",
        response=httpx.Response(400, request=_REQUEST, json=body),
        body=body,
    )


def _overloaded() -> anthropic.APIStatusError:
    return anthropic.APIStatusError(
        "Error code: 529 - overloaded",
        response=httpx.Response(529, request=_REQUEST),
        body=None,
    )


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    # Cooldowns of zero seconds: the retry path runs for real, it just does not wait.
    monkeypatch.setattr(
        retry_mod,
        "provider_retry_policy",
        lambda: ProviderRetryPolicy(max_retries=2, base_cooldown_s=0.0, max_cooldown_s=0.0),
    )


class _FilingAdapter:
    """A provider adapter scripted to run one tool, write the report, and file it.

    ``failures`` are raised first, one per call — the provider's network, faked. ``fail_at``
    raises a 400 in place of the scripted step of that number (3 = after the report is written,
    before ``turn_end``).
    """

    def __init__(self, failures=(), *, tag: str = "w", fail_at: int | None = None):
        self.failures = list(failures)
        self.calls = 0
        self.tag = tag
        self.fail_at = fail_at
        self._step = 0
        self.seeds: list[str] = []  # the task payload of each turn this adapter answered
        self.requests: list[list] = []  # every request's messages, as sent

    async def call(self, messages, config, **kwargs):
        self.calls += 1
        self.requests.append(list(messages))
        if self.failures:
            raise self.failures.pop(0)
        payload = _fresh_turn_payload(messages)
        if payload is not None:  # a fresh turn: its task payload has no model turn after it
            self._step = 0
            self.seeds.append(payload)
        self._step += 1
        if self._step == self.fail_at:
            raise _too_long()
        if self._step == 1:
            return ModelResponse(
                content="loading", stop="tool_use",
                tool_calls=[ToolCall(id=f"{self.tag}1", name="tk_load", arguments={})],
            )
        if self._step == 2:
            return ModelResponse(content="writing", stop="tool_use", tool_calls=[
                ToolCall(id=f"{self.tag}2", name="write_report", arguments={"content": (
                    f"# summary\n{self.tag} did the fit\n# status\nsucceeded\n"
                    f"# findings\n- {self.tag} finding\n# figures\n- [self:1]\n"
                )}),
            ])
        return ModelResponse(content="done", stop="tool_use", tool_calls=[
            ToolCall(id=f"{self.tag}3", name=TURN_END_TOOL, arguments={"summary": "filed"}),
        ])


def _fresh_turn_payload(messages) -> str | None:
    """The task payload when no model turn follows it (a turn's first call), else ``None``.

    A worker's later turn carries its earlier turns first (the session history rebuilt from the
    ledger), so a fresh turn is recognised by its own payload being last, not by position.
    """
    for message in reversed(messages):
        if isinstance(message, ModelResponse):
            return None
        content = getattr(message, "content", None)
        if getattr(message, "role", None) == "user" and isinstance(content, str):
            try:  # the payload leads; a sanitiser note may follow it (A2)
                data = json.JSONDecoder().raw_decode(content)[0]
            except ValueError:
                continue
            if isinstance(data, dict) and "task" in data:
                return content
    return None


class _BrokenAdapter:
    """Raises the same exception on every call."""

    def __init__(self, exc: BaseException):
        self.exc = exc
        self.calls = 0

    async def call(self, messages, config, **kwargs):
        self.calls += 1
        raise self.exc


def _worker(tmp_path, adapter, index: int, monitor: RunMonitor, *,
            provider: str = "anthropic") -> AnalystAgent:
    # A real file: `turn_end` refuses a cited figure that is not on disk.
    png = tmp_path / f"fit{index}.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([index]))
    fig = {
        "path": str(png), "caption": "fit", "mime_type": "image/png",
        "produced_by": "tk_load", "created_at": datetime.now(UTC).isoformat(),
        "sha256": hashlib.sha256(png.read_bytes()).hexdigest(),
    }
    handle = ModelHandle(
        role="analyst_worker",
        config=RoleModelConfig(name="fake", provider=provider, model="fake-model"),
        provider=adapter,
    )
    worker = AnalystAgent(
        model=handle,
        prompt="p",
        sandbox=_FakeSandbox(tool_fn=lambda m, f, a: {
            "exit_code": 0, "stdout": "loaded", "figures": [fig]}),
        registry=_FakeRegistry(known={"tk_load"}, mcp=set()),
        monitor=monitor,
    )
    worker.agent_key = f"analyst_worker_{index}"
    worker.report_dir = tmp_path / f"w{index}"
    return worker


def _monitor(tmp_path) -> RunMonitor:
    """A ledger as production keeps one: every event, written to ``monitor.jsonl``."""
    return RunMonitor(jsonl_path=tmp_path / "ledger" / "monitor.jsonl")


def _events(monitor: RunMonitor, name: str) -> list:
    return [e for e in monitor.events if e.event == name]


# ── the unit ────────────────────────────────────────────────────────────────


def test_a_400_ends_the_workers_turn_as_its_own_recorded_failure(tmp_path):
    monitor = _monitor(tmp_path)
    adapter = _BrokenAdapter(_too_long())
    worker = _worker(tmp_path, adapter, 0, monitor)

    with pytest.raises(ModelCallFailed) as caught:
        asyncio.run(worker.run_brief("q", sender="analyst_lead"))

    assert caught.value.agent == "analyst_worker_0" and caught.value.action == "brief"
    assert isinstance(caught.value.cause, anthropic.BadRequestError)
    # A 400 is not waited out: exactly one request reached the provider.
    assert adapter.calls == 1
    (event,) = _events(monitor, "analyst.brief.model_call_failed")
    assert event.level == 1 and event.actor == "analyst_worker_0"
    assert event.data["status_code"] == 400 and event.data["filed"] is False
    assert "prompt is too long" in event.data["error"]
    assert event.data["iteration"] == 0


def test_a_transient_error_keeps_todays_retry_and_the_worker_files(tmp_path):
    monitor = _monitor(tmp_path)
    adapter = _FilingAdapter([_overloaded()], tag="w0")
    worker = _worker(tmp_path, adapter, 0, monitor)

    report = asyncio.run(worker.run_brief("q", sender="analyst_lead"))

    assert report.summary == "w0 did the fit" and report.status == "succeeded"
    assert adapter.calls == 4  # one 529, retried, then the three scripted turns
    assert not _events(monitor, "analyst.brief.model_call_failed")


def test_a_spent_retry_budget_is_contained_like_a_400(tmp_path):
    monitor = _monitor(tmp_path)
    adapter = _BrokenAdapter(_overloaded())
    worker = _worker(tmp_path, adapter, 0, monitor)

    with pytest.raises(ModelCallFailed):
        asyncio.run(worker.run_brief("q", sender="analyst_lead"))
    assert adapter.calls == 3  # first try + max_retries=2
    assert _events(monitor, "analyst.brief.model_call_failed")


def test_any_exception_the_model_call_raises_ends_the_workers_turn_recorded(tmp_path):
    """A4 (ruling 2026-11-04): not only a provider error — an exception raised below the loop
    (here by the adapter) ends the unit's turn as its recorded failure, never the run."""
    monitor = _monitor(tmp_path)
    worker = _worker(tmp_path, _BrokenAdapter(ValueError("adapter bug")), 0, monitor)

    with pytest.raises(ModelCallFailed) as caught:
        asyncio.run(worker.run_brief("q", sender="analyst_lead"))
    assert isinstance(caught.value.cause, ValueError) and caught.value.status_code is None
    (event,) = _events(monitor, "analyst.brief.model_call_failed")
    assert event.level == 1 and event.actor == "analyst_worker_0"
    assert event.data["error_type"] == "ValueError" and "adapter bug" in event.data["error"]
    assert event.data["filed"] is False
    assert "ValueError" in event.summary


# ── the debate ──────────────────────────────────────────────────────────────


class _LeadAdapter:
    """The lead's provider: records each request, cites worker 1's figure, files."""

    def __init__(self, *, fail: BaseException | None = None):
        self.fail = fail
        self.requests: list[list] = []

    async def call(self, messages, config, **kwargs):
        self.requests.append(list(messages))
        if self.fail is not None:
            raise self.fail
        if _fresh_turn_payload(messages) is not None:
            return ModelResponse(content="writing", stop="tool_use", tool_calls=[
                ToolCall(id="l1", name="write_report", arguments={"content": (
                    "# summary\nlead synthesis over the worker that filed\n# status\nsucceeded\n"
                    "# findings\n- the fit stands on one worker\n# figures\n- [analyst_worker_1:1]\n"
                )}),
            ])
        return ModelResponse(content="done", stop="tool_use", tool_calls=[
            ToolCall(id="l2", name=TURN_END_TOOL, arguments={"summary": "filed"}),
        ])


def _real_lead(tmp_path, adapter, monitor, *, provider: str = "anthropic") -> AnalystAgent:
    lead = AnalystAgent(
        model=ModelHandle(
            role="analyst_lead",
            config=RoleModelConfig(name="fake", provider=provider, model="fake-lead"),
            provider=adapter,
        ),
        prompt="p",
        monitor=monitor,
    )
    lead.report_dir = tmp_path / "lead"
    lead.tools = ReadOnlyToolProvider(roots=[tmp_path])
    return lead


def _text(message) -> str:
    return message.content if isinstance(getattr(message, "content", None), str) else ""


def test_a_text_the_failed_call_carried_reaches_the_next_turn(tmp_path):
    """Delivered into the failed request, the text is in that turn's ledger history, which the
    worker's next turn carries (B2) — so it arrives there exactly once, and is not re-queued."""
    monitor = _monitor(tmp_path)
    adapter = _FilingAdapter([_too_long()], tag="w0")
    worker = _worker(tmp_path, adapter, 0, monitor)
    worker.run_control = RunControl()
    worker.run_control.add_steer("analyst_worker_0", "check the background region")
    worker._kept_turn = {"messages": [], "stale": True}  # a turn filed in an earlier round

    with pytest.raises(ModelCallFailed):
        asyncio.run(worker.run_brief("q", sender="analyst_lead"))
    assert any("check the background region" in _text(m) for m in adapter.requests[0])
    # Nothing re-queued, and the stale kept turn can no longer be resumed.
    assert not worker.run_control.has_inbox("analyst_worker_0")
    assert not worker.has_kept_turn()
    (event,) = _events(monitor, "analyst.brief.model_call_failed")
    assert event.data["requeued_texts"] == 0

    report = asyncio.run(worker.run_brief("q", sender="analyst_lead"))
    assert report.summary == "w0 did the fit"
    second_turn = adapter.requests[1]
    # The next turn opens with one compaction record of the earlier turn (B5b), which restates the
    # human's words by code — pinned, and in the conversation thread (B5c) — and it is not
    # re-queued as a message of its own.
    joined = "\n".join(_text(m) for m in second_turn)
    assert joined.count("check the background region") == 2
    assert 'human → you: "check the background region' in joined


def test_a_text_held_behind_a_server_tool_is_requeued_once(tmp_path, monkeypatch):
    """Held texts never reached the model; they too go back to the inbox, exactly once."""
    import auto_research.agents.roles as roles_mod

    # The hold rule is not under test: force the "unresolved server tool" branch.
    monkeypatch.setattr(roles_mod, "_last_turn_has_unresolved_server_tool", lambda messages: True)
    monitor = _monitor(tmp_path)
    adapter = _FilingAdapter([_too_long()], tag="w0")
    worker = _worker(tmp_path, adapter, 0, monitor)
    worker.run_control = RunControl()
    worker.run_control.add_steer("analyst_worker_0", "check the background region")

    with pytest.raises(ModelCallFailed):
        asyncio.run(worker.run_brief("q", sender="analyst_lead"))
    assert not any("background region" in _text(m) for m in adapter.requests[0])
    entries = worker.run_control.drain_inbox("analyst_worker_0")
    assert [e.render().split("\n\n")[0] for e in entries] == ["[Human steer] check the background region"]
    (event,) = _events(monitor, "analyst.brief.model_call_failed")
    assert event.data["requeued_texts"] == 1


def _seated(tmp_path, adapter, monitor) -> AnalystAgent:
    """A worker seated on the quick channel, so a filed turn is kept (E12)."""
    from auto_research.hitl.router import SeatRouter

    worker = _worker(tmp_path, adapter, 0, monitor)
    worker.run_control = RunControl(ledger=monitor)
    worker.channel = SeatRouter(worker.run_control, monitor=monitor)
    worker.channel.register(worker.agent_key, worker)
    return worker


def test_a_failed_resume_clears_the_turn_it_was_resuming(tmp_path):
    monitor = _monitor(tmp_path)
    adapter = _FilingAdapter(tag="w0")
    worker = _seated(tmp_path, adapter, monitor)
    asyncio.run(worker.run_brief("q", sender="analyst_lead"))
    assert worker.has_kept_turn()

    adapter.failures = [_too_long()]
    # A resume runs because a text arrived (an empty inbox has nothing to resume for).
    worker.run_control.add_steer(worker.agent_key, "one more thing")
    with pytest.raises(ModelCallFailed) as caught:
        asyncio.run(worker.resume())
    assert caught.value.action == "resume"
    assert not worker.has_kept_turn()


class _ReplacingAdapter(_FilingAdapter):
    """Fails once; just before failing, a concurrent turn of the same seat files (E12)."""

    def __init__(self, worker_ref: dict, newer: dict, **kwargs):
        super().__init__(**kwargs)
        self.worker_ref = worker_ref
        self.newer = newer
        self.armed = False

    async def call(self, messages, config, **kwargs):
        if self.armed:
            self.armed = False
            self.worker_ref["w"]._kept_turn = self.newer
            raise _too_long()
        return await super().call(messages, config, **kwargs)


def test_a_failed_resume_keeps_a_newer_turn_filed_meanwhile(tmp_path):
    monitor = _monitor(tmp_path)
    ref: dict = {}
    newer = {"messages": [], "tools": None, "state": {}, "declared": [], "kwargs": {}}
    adapter = _ReplacingAdapter(ref, newer, tag="w0")
    worker = _seated(tmp_path, adapter, monitor)
    ref["w"] = worker
    asyncio.run(worker.run_brief("q", sender="analyst_lead"))

    adapter.armed = True
    worker.run_control.add_steer(worker.agent_key, "one more thing")
    with pytest.raises(ModelCallFailed):
        asyncio.run(worker.resume())
    assert worker._kept_turn is newer


def test_cancellation_is_never_contained(tmp_path):
    monitor = _monitor(tmp_path)
    worker = _worker(tmp_path, _BrokenAdapter(asyncio.CancelledError()), 0, monitor)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(worker.run_brief("q", sender="analyst_lead"))
    assert not _events(monitor, "analyst.brief.model_call_failed")


def test_a_google_error_records_its_status_from_code(tmp_path):
    monitor = _monitor(tmp_path)
    worker = _worker(
        tmp_path,
        _BrokenAdapter(genai_errors.ClientError(400, {"error": {"message": "too long"}})),
        0, monitor,
    )

    with pytest.raises(ModelCallFailed) as caught:
        asyncio.run(worker.run_brief("q", sender="analyst_lead"))
    assert caught.value.status_code == 400
    assert _events(monitor, "analyst.brief.model_call_failed")[0].data["status_code"] == 400


# ── A4: every role, through its real turn method and its graph path ─────────


def test_the_librarians_failed_model_call_ends_its_pass_recorded(tmp_path):
    from auto_research.agents.roles import LibrarianIOAgent
    from tests.test_librarian import FakeStorage

    monitor = _monitor(tmp_path)
    adapter = _BrokenAdapter(ValueError("takes no document input"))
    agent = LibrarianIOAgent(
        sources={}, storage=FakeStorage(), monitor=monitor,
        model=ModelHandle(
            role="librarian_io",
            config=RoleModelConfig(name="fake", provider="anthropic", model="fake-lib"),
            provider=adapter,
        ),
        prompt="p",
    )
    agent.report_dir = tmp_path / "librarian_io"

    with pytest.raises(ModelCallFailed) as caught:
        asyncio.run(agent.run_brief("find the lag", sender="reviewer"))
    assert caught.value.agent == "librarian_io" and caught.value.action == "brief"
    assert adapter.calls == 1
    (event,) = _events(monitor, "librarian_io.brief.model_call_failed")
    assert event.level == 1 and event.data["error_type"] == "ValueError"


def test_a_fault_building_the_tool_schemas_is_not_recorded_as_a_failed_model_call(tmp_path):
    """Containment covers what the model call raises; our own schema code fails as itself."""
    monitor = _monitor(tmp_path)
    worker = _worker(tmp_path, _FilingAdapter(tag="w0"), 0, monitor)

    def _broken():
        raise TypeError("schema bug")

    worker.registry.tool_definitions = _broken
    with pytest.raises(TypeError, match="schema bug"):
        asyncio.run(worker.run_brief("q", sender="analyst_lead"))
    assert not _events(monitor, "analyst.brief.model_call_failed")

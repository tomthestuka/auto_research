"""The openai-codex unit runtime (Phase 3 step 3, row AO): ``units.runtimes.openai_codex``.

A worker seat built as production builds it (the freeze suite's :class:`Run`: ``wire_seats``, the
jailed REPL, the door) runs its turn on the **real Codex app-server**, jailed as production jails it,
through production's driver (``units.runtime.driver_for`` → ``SessionDriver``). Faked: only the
provider network, a scripted Responses API on the loopback interface (:class:`FakeResponses`) that
the member's ``base_url`` points at. Slow tier: each such test starts a run and the app-server in
bwrap. Quick tier: the error classification and the notification mapping.

The E13 race (a steer Codex records after the turn's last request) cannot be produced through the
provider network, so its mapping is tested on the notifications Codex sends in that case (spike P3),
fed to the runtime's own notification mapping.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.invariants.drivers import open_run, report_content, report_tools

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


# ── the provider network: a scripted Responses API ─────────────────────────────────────────


class FakeResponses:
    """``POST /v1/responses`` answered from ``script``, one entry per request: a list of output
    items (or ``{"items": [...], "usage": False}``, a response that reports no usage, or
    ``{"items": [...], "usage": <int>}``, one whose prompt took that many input tokens), or a callable
    of the request body returning one. ``hold``: an event the stream waits on
    before its completion (a request still streaming). Each request body is kept (``requests``)."""

    def __init__(self, script: list[Any]) -> None:
        from starlette.applications import Starlette
        from starlette.routing import Route

        self.script = list(script)
        self.requests: list[dict] = []
        self.holds: dict[int, asyncio.Event] = {}
        self._ids = itertools.count(1)
        self.app = Starlette(routes=[Route("/v1/responses", self._responses, methods=["POST"])])
        self._server: Any = None

    async def start(self) -> str:
        from auto_research.sandbox.coder.escalation_server import LoopbackServer

        self._server = LoopbackServer()
        await self._server.start(self.app)
        return self._server.url("/v1")

    async def aclose(self) -> None:
        if self._server is not None:
            await self._server.aclose()

    async def _responses(self, request: Any) -> Any:
        from starlette.responses import JSONResponse, StreamingResponse

        body = await request.json()
        index = len(self.requests)
        self.requests.append(body)
        step = self.script.pop(0) if self.script else [message("(the script ended)")]
        if isinstance(step, int):  # an HTTP error status
            return JSONResponse({"error": {"message": "refused by the scripted provider",
                                           "type": "invalid_request_error"}}, status_code=step)
        items = step(body) if callable(step) else step
        usage = not (isinstance(items, dict) and items.get("usage") is False)
        prompt = items.get("usage") if isinstance(items, dict) and isinstance(items.get("usage"), int) \
            and not isinstance(items.get("usage"), bool) else 120
        items = items["items"] if isinstance(items, dict) else items
        rid = f"resp_{next(self._ids)}"
        hold = self.holds.get(index)

        async def stream():
            def event(payload: dict) -> str:
                return f"event: {payload['type']}\ndata: {json.dumps(payload)}\n\n"

            yield event({"type": "response.created", "response": {"id": rid}})
            for n, item in enumerate(items):
                item = {"id": f"it_{rid}_{n}", **item}
                yield event({"type": "response.output_item.added", "output_index": n, "item": item})
                yield event({"type": "response.output_item.done", "output_index": n, "item": item})
            if hold is not None:
                await hold.wait()
            if not usage:  # a provider that reports no usage
                yield event({"type": "response.completed", "response": {"id": rid}})
                return
            yield event({"type": "response.completed", "response": {"id": rid, "usage": {
                "input_tokens": prompt, "input_tokens_details": {"cached_tokens": 20},
                "output_tokens": 9, "output_tokens_details": {"reasoning_tokens": 3}, "total_tokens": prompt + 9}}})

        return StreamingResponse(stream(), media_type="text/event-stream")


def message(text: str) -> dict:
    return {"type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text}]}


def door_call(tool: str, arguments: dict, call_id: str) -> dict:
    """A call of one of the door's tools, as the model emits it (Codex's MCP namespace)."""
    return {"type": "function_call", "namespace": "mcp__guard", "name": tool,
            "arguments": json.dumps(arguments), "call_id": call_id}


def shell_call(command: str, call_id: str, **extra: Any) -> dict:
    """Codex's shell (``exec_command``: unified exec as Codex ships it, a command still running past
    its wait going on in the background)."""
    return {"type": "function_call", "name": "exec_command",
            "arguments": json.dumps({"cmd": command, **extra}), "call_id": call_id}


def reasoning() -> dict:
    return {"type": "reasoning", "summary": []}


def filing(role: str = "worker", prefix: str = "call") -> list[list[dict]]:
    """Two requests: the report written, then ``turn_end``."""
    write, _, end = report_tools(role)
    return [[door_call(write, {"content": report_content(role)}, f"{prefix}_write")],
            [door_call(end, {"summary": "filed"}, f"{prefix}_end")]]


def _gpt_worker_model() -> str:
    """The worker's OpenAI member's model in this repository's configuration."""
    roles = yaml.safe_load((REPO / "config" / "models.yaml").read_text())["roles"]
    return next(m["model"] for m in roles["analyst"]["members"] if m["provider"] == "openai")


def on_codex(run: Any, url: str, role: str = "worker") -> Any:
    """Put ``role``'s seat on openai-codex: its member names the runtime (as ``harness:`` does in
    ``models.yaml``) and the fake provider's endpoint; production's ``driver_for`` builds its driver."""
    from auto_research.units.runtime import SessionDriver, driver_for

    unit = run.seats[role]
    member = unit.model.config.model_copy(update={
        "provider": "openai", "model": _gpt_worker_model(), "harness": "openai-codex", "base_url": url,
        "key_env": None, "parameters": {"reasoning": {"effort": "low"}}})
    unit.model = dataclasses.replace(unit.model, config=member)
    unit.prompt = unit._default_prompt()  # as a seat built on this member reads it (ruling b)
    unit.driver = None
    unit.__dict__.pop("_driver", None)
    driver = unit.driver
    assert isinstance(driver, SessionDriver)
    return driver


def _events(turn: Any, suffix: str) -> list[dict]:
    return [e for e in turn.events if e["event"].endswith("." + suffix)]


async def _turn_on_codex(tmp_path: Path, script: list[Any], body: Callable[[Any, FakeResponses, Any], Any]) -> Any:
    fake = FakeResponses(script)
    url = await fake.start()
    try:
        async with open_run(tmp_path) as run:
            driver = on_codex(run, url)
            try:
                return await body(run, fake, driver)
            finally:
                await driver.close()
    finally:
        await fake.aclose()


# ── a filed turn ───────────────────────────────────────────────────────────────────────────


def _session(driver: Any) -> Any:
    """The driver's one kept session's runtime."""
    (entry,) = driver._sessions.values()
    return entry[1]


@pytest.mark.slow
def test_a_worker_files_on_codex_through_its_door(tmp_path):
    """Codex's shell call is a log (runtime_tool_call/result) run inside the unit's jail (this
    repository is absent there); the report and ``turn_end`` pass the door under the model's own
    call ids; the acceptance interrupts the Codex turn and files. The request Codex sends carries our
    prompt, our door's tools minus the basic ones it replaces, its one-shot shell, its MCP resource
    tools and web search, and no other tool (the exact set: a tool a new Codex adds by default fails
    here). Codex waits on a door call longer than the longest call the configuration allows."""
    from auto_research.env import coder_wait_limits_s
    from auto_research.units.runtimes import BASIC_TOOLS

    write, _, end = report_tools("worker")
    probe = (f"test -e {REPO}/CLAUDE.md && echo repo-visible || echo repo-absent; echo seen-by-shell; "
             "echo PY: $(command -v python) PP: $PYTHONPATH; "
             "echo ENV: $(env | cut -d= -f1 | tr '\\n' ' '); echo HOME: $(ls -a $CODEX_HOME $CODEX_HOME/.tmp 2>&1)")
    script = [[message("I will look first."), shell_call(probe, "call_sh")], *filing()]

    async def body(run, fake, driver):
        # Timing only: the driver records each request slowly, so a door call that did not wait for
        # the driver to read its request would run under the request before it.
        unit = run.seats["worker"]
        record = unit._history_model

        async def slow(*args, **kwargs):
            await asyncio.sleep(0.3)
            return await record(*args, **kwargs)

        unit._history_model = slow
        turn = await run.turn("worker", [])
        runtime = _session(driver)
        overrides = list(runtime._client.config.config_overrides)
        registry = run.seats["worker"].registry
        prefix = (run.seats["worker"].sandbox.environment.prefix, run.toolkit_root)
        ceilings = [registry.call_timeout_ceiling(registry.kind_for_function(d["name"]))
                    for d in registry.tool_definitions()]
        return turn, list(fake.requests), overrides, ceilings, prefix

    turn, requests, overrides, ceilings, prefix = asyncio.run(_turn_on_codex(tmp_path, script, body))
    assert turn.filed, turn.error
    calls = _events(turn, "tool_call")
    assert [(c["data"]["tool"], c["data"]["tool_call_id"]) for c in calls] == [
        (write, "call_write"), (end, "call_end")]
    assert all("call_id_minted" not in c["data"] for c in calls)
    shell = _events(turn, "runtime_tool_call")
    assert [(e["data"]["tool"], e["data"]["tool_call_id"]) for e in shell] == [("commandExecution", "call_sh")]
    # Each call runs once the driver read the request holding it: the request's own iteration.
    assert [e["data"]["iteration"] for e in [*shell, *calls]] == [1, 2, 3]
    (result,) = _events(turn, "runtime_tool_result")
    text = result["data"]["text"]
    assert "seen-by-shell" in text and "repo-absent" in text
    # The shell holds neither the door's token nor the model key, no key file sits in Codex's home,
    # and no plugin marketplace was synced into it.
    # Ruling (a): the shell runs in the unit's default environment (its REPL's interpreter first).
    prefix, toolkit = prefix
    python, paths = (part.strip() for part in text.split("PY:")[1].split("ENV:")[0].split("PP:"))
    assert Path(python).resolve().is_relative_to(Path(prefix).resolve()), (python, prefix)
    assert str(toolkit) in paths.split(":"), paths  # the activation's toolkit path
    names = text.split("ENV:")[1].split("HOME:")[0].split()
    assert "CODEX_HOME" in names and not {"AR_DOOR_TOKEN", "OPENAI_API_KEY"} & set(names)
    home = text.split("HOME:")[1]
    inside_home = "/home/ar/.codex"  # the session's CODEX_HOME inside the jail (``agent_jail``), listed
    assert f"{inside_home}:" in home and "auth.json" not in home and "plugins" not in home
    assert not _events(turn, "after_accept")

    first = requests[0]
    tools = {t.get("name"): t for t in first["tools"]}
    served = {t["name"] for t in tools["mcp__guard"]["tools"]}
    assert {write, end} <= served and not served & BASIC_TOOLS
    # Codex 0.171: the shell is unified exec as shipped (``exec_command`` + ``write_stdin``, ruling
    # S2); nothing else beyond the door, the MCP resource tools and the hosted web search.
    assert sorted((t["type"], t.get("name")) for t in first["tools"]) == sorted([
        ("function", "exec_command"), ("function", "write_stdin"), ("function", "list_mcp_resources"),
        ("function", "list_mcp_resource_templates"), ("function", "read_mcp_resource"),
        ("namespace", "mcp__guard"), ("web_search", None)])
    # Codex 0.148+ sends parallel calls on unless the model uses Responses Lite (bundled OpenAI
    # models only; the catalog rewrite turns it off for direct tools); a
    # response's calls form one Request (``rawResponse/completed``).
    assert first["parallel_tool_calls"] is True
    # Codex 0.162+ sends the base instructions as the first developer message, not ``instructions``.
    developer = [json.dumps(i["content"]) for i in first["input"] if i.get("role") == "developer"]
    prompt = (REPO / "prompts" / "analyst.md").read_text().strip().splitlines()[0]
    assert json.dumps(prompt)[1:-1] in developer[0] and not any("You are Codex" in d for d in developer)
    assert "instructions" not in first
    # Ruling (b): the runtime's tool-name note sits in our prompt (``baseInstructions``).
    note = (REPO / "prompts" / "runtime_openai-codex.md").read_text().strip().splitlines()[2]
    assert json.dumps(note)[1:-1] in developer[0]
    assert first["reasoning"]["effort"] == "low"
    assert not any("environment_context" in json.dumps(item) for item in first["input"])

    (timeout,) = [int(o.split("=", 1)[1]) for o in overrides if o.startswith("mcp_servers.guard.tool_timeout_sec=")]
    assert ceilings and timeout > max(*ceilings, coder_wait_limits_s()[2])


@pytest.mark.slow
def test_a_text_arriving_mid_turn_is_steered_into_the_next_request(tmp_path):
    """A notice reaching the worker while Codex runs its shell is steered into the Codex turn,
    recorded shown once, and read by the next request (so it is answered, not handed back)."""
    def first(run):
        def step(body):
            run.control.add_steer(run.unit("worker"), "the mid-turn note", sender="runtime", kind="notice")
            return [shell_call("sleep 1; echo slept", "call_sh")]
        return step

    async def body(run, fake, driver):
        fake.script.insert(0, first(run))
        turn = await run.turn("worker", [])
        return turn, list(fake.requests), list(run.control.peek_inbox(run.unit("worker")))

    turn, requests, inbox = asyncio.run(_turn_on_codex(tmp_path, filing(), body))
    assert turn.filed, turn.error
    assert not inbox
    shown = [e for e in turn.events if "the mid-turn note" in json.dumps(e.get("data", {}))
             and e["event"].endswith(".notice")]
    assert len(shown) == 1
    texts = [json.dumps(r["input"]) for r in requests]
    assert "the mid-turn note" not in texts[0] and "the mid-turn note" in texts[1]


@pytest.mark.slow
def test_a_text_taken_while_turn_end_runs_comes_back_in_full(tmp_path):
    """A notice steered into the Codex turn while its ``turn_end`` call waits at the door: the
    acceptance interrupts the turn before Codex recorded the steer, and Codex drops it; the driver
    gets it back in full (not as a pointer into the thread), so the next delivery carries its words."""
    def end_step(run):
        def step(body):
            run.control.add_steer(run.unit("worker"), "the closing note", sender="runtime", kind="notice")
            return filing()[1]
        return step

    async def body(run, fake, driver):
        fake.script[1] = end_step(run)
        turn = await run.turn("worker", [])
        inbox = [(e.in_conversation, e.render()) for e in run.control.peek_inbox(run.unit("worker"))]
        return turn, list(fake.requests), inbox  # read before the session closes

    turn, requests, inbox = asyncio.run(_turn_on_codex(tmp_path, filing(), body))
    assert turn.filed, turn.error
    shown = [e for e in turn.events if e["event"].endswith(".notice") and "the closing note" in json.dumps(e["data"])]
    assert len(shown) == 1  # steered into the Codex turn, not left queued
    ((pointer, rendered),) = inbox
    assert not pointer and "the closing note" in rendered
    assert all("the closing note" not in json.dumps(r["input"]) for r in requests)


@pytest.mark.slow
def test_a_stop_while_codex_runs_its_shell_leaves_no_shell_running(tmp_path):
    """``/stop`` while Codex's shell command runs: the turn is cancelled, the Codex turn interrupted,
    and no command it started outlives it."""
    marker = f"sleep 301.{os.getpid() % 1000}"

    def running() -> bool:
        return bool(subprocess.run(["pgrep", "-f", marker], capture_output=True).stdout.strip())

    seen: list[bool] = []

    async def stop(run: Any) -> None:
        for _ in range(300):
            if running():
                break
            await asyncio.sleep(0.1)
        seen.append(running())
        await run.command("/stop")  # cancels the run's task, as production's /stop does

    async def body(run, fake, driver):
        stopper = asyncio.ensure_future(stop(run))
        with pytest.raises(asyncio.CancelledError):
            await run.turn("worker", [])
        await stopper
        for _ in range(50):
            if not running():
                break
            await asyncio.sleep(0.1)
        return running()

    still = asyncio.run(_turn_on_codex(tmp_path, [[shell_call(f"{marker}; echo never", "call_bg")]], body))
    assert seen == [True] and not still


@pytest.mark.slow
def test_a_shell_command_after_turn_end_in_its_response_never_runs(tmp_path):
    """Review LV2 item 4: one response holds ``turn_end`` then a shell command. Codex has no
    pre-tool hook, so the door holds the accepted ``turn_end``'s result until the turn's interrupt
    is sent: the command never starts (it ran when it raced the interrupt)."""
    write, _, end = report_tools("worker")
    script = [[door_call(write, {"content": report_content("worker")}, "call_w")],
              [door_call(end, {"summary": "filed"}, "call_e"),
               shell_call("touch /home/ar/marker_started; echo RAN-AFTER-ACCEPT", "call_after")]]

    async def body(run, fake, driver):
        turn = await run.turn("worker", [])
        await asyncio.sleep(2)
        return turn, (_session(driver)._home / "marker_started").exists()

    for _ in range(2):
        turn, ran = asyncio.run(_turn_on_codex(tmp_path / f"r{_}", script, body))
        assert turn.filed, turn.error
        texts = [e["data"]["text"] for e in _events(turn, "runtime_tool_result")]
        assert not ran and not any("RAN-AFTER-ACCEPT" in t for t in texts)


@pytest.mark.slow
def test_a_stream_dropped_after_a_door_call_frames_its_request_at_the_call(tmp_path):
    """Review LV2 item 1: the provider's stream drops after a door call's item, so Codex sends no
    end of that response and runs the call before it retries; the request is framed at the call
    after ``codex_response_grace_s``, so the call runs and is counted at once instead of waiting out the
    door's timeout (recorded)."""
    from starlette.responses import StreamingResponse

    from auto_research.env import runtime_timeouts
    from auto_research.units.runtimes.openai_codex import LATE_EVENT

    class Dropping(FakeResponses):
        async def _responses(self, request: Any) -> Any:
            if self.requests:
                return await super()._responses(request)
            self.requests.append(await request.json())

            async def stream():
                def event(payload: dict) -> str:
                    return f"event: {payload['type']}\ndata: {json.dumps(payload)}\n\n"

                yield event({"type": "response.created", "response": {"id": "resp_drop"}})
                item = {"id": "it_drop", **door_call("list_peers", {}, "call_lost")}
                yield event({"type": "response.output_item.added", "output_index": 0, "item": item})
                yield event({"type": "response.output_item.done", "output_index": 0, "item": item})
                await asyncio.sleep(0.5)
                raise RuntimeError("the connection dropped")

            return StreamingResponse(stream(), media_type="text/event-stream")

    async def go():
        import time

        fake = Dropping(filing())
        url = await fake.start()
        try:
            async with open_run(tmp_path) as run:
                driver = on_codex(run, url)
                try:
                    started = time.monotonic()
                    turn = await asyncio.wait_for(run.turn("worker", []), 120)
                    return turn, time.monotonic() - started
                finally:
                    await driver.close()
        finally:
            await fake.aclose()

    turn, took = asyncio.run(go())
    assert turn.filed, turn.error
    assert [e["data"]["tool_call_id"] for e in _events(turn, "tool_call")] == ["call_lost", "call_write", "call_end"]
    assert [e["data"]["iteration"] for e in _events(turn, "tool_call")] == [1, 2, 3]
    assert _events(turn, LATE_EVENT) and took < runtime_timeouts().codex_response_grace_s + 40


@pytest.mark.slow
def test_codexs_shell_commands_run_without_network_and_the_rest_works(tmp_path):
    """LV2 ruling 4: the shell's commands have no network (Codex's seccomp filter under the session's
    permission profile, no nested sandbox), while files are read and written as before, the door
    files the report and the model is reached; a command asking for escalated permissions is refused
    (approvals ``never``), never run unsandboxed."""
    command = ("curl -sS -m 5 -o /dev/null https://example.com; echo curl_rc=$?; "
               "python3 -c 'import socket; socket.create_connection((\"127.0.0.1\", 9), 3)' 2>&1 | tail -1; "
               "head -c 11 /etc/os-release; echo; echo hi > $HOME/probe_w && cat $HOME/probe_w && echo wrote")
    script = [[shell_call(command, "call_net")],
              [shell_call("curl -sS -m 5 https://example.com", "call_esc", sandbox_permissions="require_escalated",
                          justification="the network")], *filing()]

    async def body(run, fake, driver):
        return await run.turn("worker", []), list(fake.requests)

    turn, requests = asyncio.run(_turn_on_codex(tmp_path, script, body))
    assert turn.filed, turn.error and len(requests) >= 4
    results = {e["data"]["tool_call_id"]: e["data"]["text"] for e in _events(turn, "runtime_tool_result")}
    text = results["call_net"]
    assert "curl_rc=0" not in text and "Operation not permitted" in text
    assert "PRETTY_NAME" in text and "hi\nwrote" in text
    assert "reject" in results["call_esc"] and "<!doctype" not in results["call_esc"].lower()


@pytest.mark.slow
def test_background_shell_work_is_logged_counted_and_cleaned(tmp_path):
    """Unified exec as shipped (ruling S2): a command running past its wait goes to the background;
    ``write_stdin`` to its session is a runtime call of its own request (counted), its output a
    runtime result; the background command's completion is a runtime result of its own (the whole
    output, the exit code); a background command still running when the turn ends is ended
    (``thread/backgroundTerminals/clean``)."""
    import re

    marker = f"sleep 302.{os.getpid() % 1000}"

    def write(body: dict) -> list[dict]:
        found = re.search(r"session ID (\d+)", json.dumps(body["input"]))
        assert found, "the shell call did not go to the background"
        return [{"type": "function_call", "name": "write_stdin", "call_id": "call_in", "arguments": json.dumps(
            {"session_id": int(found.group(1)), "chars": "hi\n", "yield_time_ms": 3000})}]

    # A terminal (``tty``), so the command waits for its input rather than reading end-of-file.
    script = [[shell_call("echo started; read x; echo got$x", "call_bg", yield_time_ms=300, tty=True)], write,
              [shell_call(f"{marker}; echo never", "call_left", yield_time_ms=300)], *filing()]

    def running() -> bool:
        return bool(subprocess.run(["pgrep", "-f", marker], capture_output=True).stdout.strip())

    async def body(run, fake, driver):
        turn = await run.turn("worker", [])
        for _ in range(50):
            if not running():
                break
            await asyncio.sleep(0.1)
        return turn, running()

    turn, left = asyncio.run(_turn_on_codex(tmp_path, script, body))
    assert turn.filed, turn.error
    calls = [(e["data"]["tool"], e["data"]["tool_call_id"]) for e in _events(turn, "runtime_tool_call")]
    assert calls == [("commandExecution", "call_bg"), ("write_stdin", "call_in"), ("commandExecution", "call_left")]
    assert [e["data"]["iteration"] for e in _events(turn, "runtime_tool_call")] == [1, 2, 3]
    assert len(_events(turn, "model_turn")) == 5  # each shell request counted
    results = {e["data"]["tool_call_id"]: e["data"]["text"] for e in _events(turn, "runtime_tool_result")}
    assert "session ID" in results["call_bg"] and "started" in results["call_bg"]
    assert "gothi" in results["call_in"]
    done = results["call_bg:completed"]
    assert "started" in done and "gothi" in done and "[exit code 0]" in done
    assert not left, "a background command outlived the turn"


@pytest.mark.slow
def test_codexs_own_calls_are_logs_and_each_request_is_one(tmp_path):
    """Codex's own MCP resource tool (no setting removes it) and its shell are runtime calls, logged
    with their results and counted; text the model writes after a call in the same request adds no
    request: one ``model_turn`` per request."""
    script = [[reasoning(), {"type": "function_call", "name": "list_mcp_resources", "arguments": "{}",
                              "call_id": "call_res"}],
              [reasoning(), shell_call("echo listed", "call_sh"), message("The listing is above.")],
              *filing()]

    async def body(run, fake, driver):
        return await run.turn("worker", []), list(fake.requests)

    turn, requests = asyncio.run(_turn_on_codex(tmp_path, script, body))
    assert turn.filed, turn.error
    calls = [(e["data"]["tool"], e["data"]["tool_call_id"]) for e in _events(turn, "runtime_tool_call")]
    assert calls == [("codex.list_mcp_resources", "call_res"), ("commandExecution", "call_sh")]
    results = {e["data"]["tool_call_id"]: e["data"]["text"] for e in _events(turn, "runtime_tool_result")}
    assert set(results) == {"call_res", "call_sh"} and "listed" in results["call_sh"]
    assert len(_events(turn, "model_turn")) == 4 and len(requests) >= 4
    assert [e["data"]["iteration"] for e in _events(turn, "tool_call")] == [3, 4]


@pytest.mark.slow
def test_a_provider_that_reports_no_usage_still_files_one_request_each(tmp_path):
    """No usage in any response: each response's end (``rawResponse/completed``) still frames its
    request, with no usage, and the turn files with one ``model_turn`` per request."""
    script = [{"items": [shell_call("echo one", "call_sh")], "usage": False},
              *({"items": step, "usage": False} for step in filing())]

    async def body(run, fake, driver):
        return await run.turn("worker", []), list(fake.requests)

    turn, requests = asyncio.run(_turn_on_codex(tmp_path, script, body))
    assert turn.filed, turn.error
    assert len(_events(turn, "model_turn")) == 3
    assert [e["data"]["iteration"] for e in [*_events(turn, "runtime_tool_call"), *_events(turn, "tool_call")]] == [1, 2, 3]


@pytest.mark.slow
def test_a_provider_error_is_the_units_failed_model_call(tmp_path):
    """The provider refuses the key (HTTP 401): the Codex turn fails, and the unit's turn ends as its
    recorded failed model call with that status (account-wide); nothing is filed, the session closed."""
    from auto_research.harness.loop import ModelCallFailed

    async def body(run, fake, driver):
        turn = await run.turn("worker", [])
        return turn, dict(driver._sessions)

    turn, sessions = asyncio.run(_turn_on_codex(tmp_path, [401] * 10, body))
    assert isinstance(turn.error, ModelCallFailed), turn.error
    assert turn.error.status_code == 401 and turn.error.account_wide
    assert not turn.filed and _events(turn, "model_call_failed") and not sessions


# ── quick: what Codex reports, mapped ───────────────────────────────────────────────────────


def _note(method: str, params: dict) -> Any:
    """A notification as the SDK's reader thread hands it over (its own coercion)."""
    from openai_codex.client import CodexClient
    from openai_codex.models import UnknownNotification

    stamp = {"item/started": {"startedAtMs": 1}, "item/completed": {"completedAtMs": 1}}.get(method, {})
    note = CodexClient()._coerce_notification(method, {"threadId": "th", "turnId": "tu", **stamp, **params})
    # The raw-event notifications are untyped in the SDK, as the real reader hands them over.
    assert method.startswith("rawResponse") or not isinstance(note.payload, UnknownNotification), (method, params)
    return note


def _user(text: str, ident: str) -> dict:
    return {"type": "userMessage", "id": ident, "content": [{"type": "text", "text": text, "text_elements": []}]}


def _agent(text: str, ident: str) -> dict:
    return {"type": "agentMessage", "id": ident, "text": text}


_USAGE = {"tokenUsage": {"last": {"inputTokens": 10, "cachedInputTokens": 0, "outputTokens": 2,
                                   "reasoningOutputTokens": 0, "totalTokens": 12},
                          "total": {"inputTokens": 10, "cachedInputTokens": 0, "outputTokens": 2,
                                    "reasoningOutputTokens": 0, "totalTokens": 12}}}


def _turn_completed(status: str) -> dict:
    return {"turn": {"id": "tu", "items": [], "status": status, "error": None}}


class _Stub:
    """Codex's answers to what the runtime asks while mapping: a steer accepted, the background
    terminals cleaned."""

    def turn_steer(self, thread: str, turn: str, text: str) -> None:
        return None

    def _request_raw(self, method: str, params: dict) -> dict:
        return {}


def _mapped(notes: list[tuple[str, dict]], *, steer_after: int | None = None) -> tuple[list[Any], bool]:
    """The runtime events a Codex turn's notifications map to, and the runtime's ``keeps_unsampled``
    after them; a steer is taken after note ``steer_after`` (as the driver steers while the turn runs)."""
    from auto_research.models.types import RoleModelConfig
    from auto_research.units.runtimes.openai_codex import CodexRuntime

    class Unit:
        model = type("Handle", (), {"config": RoleModelConfig(name="m", provider="openai", model="m"),
                                    "role": "analyst"})()

    async def go():
        runtime = CodexRuntime(Unit())
        runtime._client, runtime._thread, runtime._turn = _Stub(), "th", "tu"
        for n, (method, params) in enumerate(notes):
            await runtime._on_note(_note(method, params))
            if n == steer_after:
                assert await runtime.steer("the late note") == "steer1"
        events = []
        while not runtime._events.empty():
            events.append(runtime._events.get_nowait())
        return events, runtime.keeps_unsampled

    return asyncio.run(go())


def _raw(item: dict) -> tuple[str, dict]:
    """One output item of the model response (``rawResponseItem/completed``)."""
    return ("rawResponseItem/completed", {"item": item})


def _said(text: str) -> dict:
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}


def _done(usage: dict | None = None) -> tuple[str, dict]:
    """The model response's end (``rawResponse/completed``), before its calls drain."""
    return ("rawResponse/completed", {"responseId": "resp", **({"usage": usage} if usage else {})})


_RESPONSE_USAGE = {"inputTokens": 10, "cachedInputTokens": 4, "outputTokens": 2, "reasoningOutputTokens": 1,
                   "totalTokens": 12}

_REQUEST = [("item/started", {"item": _user("hello", "u0")}), ("item/completed", {"item": _user("hello", "u0")}),
            ("item/started", {"item": _agent("", "a1")}), ("item/completed", {"item": _agent("hi", "a1")}),
            _raw(_said("hi")), _done(_RESPONSE_USAGE), ("thread/tokenUsage/updated", _USAGE)]
_LAST = len(_REQUEST) - 1


#: OpenAI's usage object of one response as ``rawResponse/completed`` carries it (probe 2026-12-02).
_OPENAI_USAGE = {"input_tokens": 10418, "input_tokens_details": {
    "cached_tokens": 0, "cache_write_tokens": 10415,
    "cache_write_tokens_details": {"ttl_30m_tokens": 10415, "ttl_12h_tokens": 0}},
    "output_tokens": 116, "output_tokens_details": {"reasoning_tokens": 20}, "total_tokens": 10534}


def test_each_codex_response_is_booked_once_at_its_end_never_from_the_threads_report():
    """The response's end books OpenAI's own usage object (priced by litellm, user ruling 2026-12-02);
    the thread's usage report, which Codex repeats after a usage-limit error, books nothing; the
    request's size is the response's whole input, counted once."""
    from auto_research.harness.runtime import Request
    from auto_research.models.types import RoleModelConfig
    from auto_research.monitor import RunMonitor
    from auto_research.observability import install_cost_meter
    from auto_research.units.runtimes.openai_codex import CodexRuntime

    luna = RoleModelConfig(name="m", provider="openai", model="gpt-5.6-luna")

    class Unit:
        role, agent_key = "analyst", "analyst"
        model = type("Handle", (), {"config": luna, "role": "analyst"})()

    done = ("rawResponse/completed", {"responseId": "resp", "usage": {
        "inputTokens": 10418, "cachedInputTokens": 0, "cacheWriteInputTokens": 10415, "outputTokens": 116,
        "reasoningOutputTokens": 20, "totalTokens": 10534}, "usageMetadata": {"amount": None,
                                                                             "metadata": _OPENAI_USAGE}})
    notes = [("item/started", {"item": _agent("", "a1")}), ("item/completed", {"item": _agent("hi", "a1")}),
             _raw(_said("hi")), done, ("thread/tokenUsage/updated", _USAGE), ("thread/tokenUsage/updated", _USAGE)]

    async def go():
        monitor = RunMonitor(chatter=10)
        meter = install_cost_meter(run_id="codex-booking", monitor=monitor)
        runtime = CodexRuntime(Unit())
        runtime._client, runtime._thread, runtime._turn = _Stub(), "th", "tu"
        for method, params in notes:
            await runtime._on_note(_note(method, params))
        return runtime._events.get_nowait(), [e.data for e in monitor.events if e.event == "cost.call"], \
            runtime.booked_through, meter, runtime._totals

    request, booked, through, meter, totals = asyncio.run(go())
    # The thread's cumulative usage, what a fork of it starts from (``fork``).
    assert totals == {"th": {"input_tokens": 10, "cached_input_tokens": 0, "cache_write_input_tokens": 0,
                             "output_tokens": 2, "reasoning_output_tokens": 0}}
    assert isinstance(request, Request) and request.response.prompt_size() == 10418
    assert through == 1 and len(booked) == 1
    (row,) = booked
    assert (row["input_tokens"], row["cache_write_tokens"], row["usage"]) == (3, 10415, _OPENAI_USAGE)
    # gpt-5.6-luna (OpenAI's page): input 0.20/M, output 1.20/M, a 30-minute cache write 1.25x input.
    assert row["total_cost_usd"] == pytest.approx(3 * 0.2e-6 + 10415 * 0.25e-6 + 116 * 1.2e-6)
    assert meter.total_usd == pytest.approx(row["total_cost_usd"])


def test_a_forks_responses_are_what_its_reports_add_to_the_thread_s_total():
    """A fork's thread takes no raw events, so its responses are booked from its usage reports as the
    change in the cumulative total it inherited from the thread (probe 2026-12-02: 32,739 = the
    thread's 10,418 + the fork's 22,321): a report Codex repeats (a usage-limit error) and an overflow
    (Codex's ``fill_to_context_window`` zeroes the counts) add nothing; a response after it does."""
    from auto_research.units.runtimes.openai_codex import _counts, _total_change

    def report(total_in: int, total_out: int, last_in: int, last_out: int) -> Any:
        breakdown = lambda i, o: {"inputTokens": i, "cachedInputTokens": 0, "cacheWriteInputTokens": 0,  # noqa: E731
                                  "outputTokens": o, "reasoningOutputTokens": 0, "totalTokens": i + o}
        return _note("thread/tokenUsage/updated", {"tokenUsage": {
            "last": breakdown(last_in, last_out), "total": breakdown(total_in, total_out),
            "modelContextWindow": 258400}}).payload.token_usage

    thread = report(10418, 5, 10418, 5)
    total = _counts(thread.total)
    booked = []
    for note in (report(32739, 10, 22321, 5),  # the fork's response
                 report(32739, 10, 22321, 5),  # repeated (a usage-limit error)
                 report(0, 0, 0, 0),  # an overflow: counts zeroed, the window filled
                 report(500, 7, 500, 7)):  # the next response
        added, total = _total_change(total, note)
        booked.append(None if added is None else (added.input_tokens, added.output_tokens))
    assert booked == [(22321, 5), None, None, (500, 7)]


def test_a_dead_threads_rollout_books_only_the_responses_past_its_recorded_count(tmp_path):
    """Each response was booked as it ended, so a rollout books those past the count its close
    recorded, and none when the process died with no close."""
    from auto_research.units.runtimes.openai_codex import _rollout_state

    rows = [{"type": "response_item", "payload": {"type": "function_call", "call_id": "c1"}},
            {"type": "token_usage_record", "payload": {"usage": {"input_tokens": 100, "cached_input_tokens": 40,
                                                                 "cache_write_input_tokens": 60, "output_tokens": 5}}},
            {"type": "token_usage_record", "payload": {"usage": {"input_tokens": 200, "cached_input_tokens": 100,
                                                                 "cache_write_input_tokens": 0, "output_tokens": 7}}}]
    rollout = tmp_path / "rollout-x.jsonl"
    rollout.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    dangling, unbooked = _rollout_state(rollout, 1)
    assert dangling == ["c1"] and [(u.input_tokens, u.cache_read_tokens, u.output_tokens) for u in unbooked] == [
        (100, 100, 7)]
    assert _rollout_state(rollout, None)[1] == []
    first = _rollout_state(rollout, 0)[1][0]
    assert (first.input_tokens, first.cache_read_tokens, first.cache_write_tokens) == (0, 40, 60)


def test_e13_a_steer_codex_recorded_after_the_last_request_is_never_sampled():
    """Spike P3's sequence: the steer is recorded after the turn's last request and the turn completes:
    no ``TextSampled`` (the driver hands it back; Codex keeps it in the thread, ``keeps_unsampled``)."""
    from auto_research.harness.runtime import Request, Stopped, TextSampled

    notes = [*_REQUEST, ("item/started", {"item": _user("the late note", "u1")}),
             ("item/completed", {"item": _user("the late note", "u1")}),
             ("turn/completed", _turn_completed("completed"))]
    events, kept = _mapped(notes, steer_after=_LAST)
    assert [type(e) for e in events] == [Request, Stopped]
    assert events[0].response.content == "hi" and not any(isinstance(e, TextSampled) for e in events)
    assert kept


def test_a_steer_codex_recorded_before_a_request_is_sampled_by_it():
    """The steer's item, then the next request begins: ``TextSampled`` comes before that request."""
    from auto_research.harness.runtime import Request, Stopped, TextSampled

    notes = [*_REQUEST, ("item/started", {"item": _user("the late note", "u1")}),
             ("item/completed", {"item": _user("the late note", "u1")}),
             ("item/started", {"item": _agent("", "a2")}), ("item/completed", {"item": _agent("noted", "a2")}),
             _raw(_said("noted")), _done(), ("thread/tokenUsage/updated", _USAGE),
             ("turn/completed", _turn_completed("completed"))]
    events, _ = _mapped(notes, steer_after=_LAST)
    assert [type(e) for e in events] == [Request, TextSampled, Request, Stopped]
    assert events[1].token == "steer1" and events[2].response.content == "noted"


@pytest.mark.parametrize("message,kind,status,provider", [
    ('{"error":{"message":"refused","type":"invalid_request_error"}}', "other", None, True),
    ("unexpected status 401 Unauthorized: refused, url: http://127.0.0.1:1/v1/responses", "other", 401, True),
    ("We're currently experiencing high demand, which may cause temporary errors.", "internalServerError", 500, True),
    ("the sandbox could not start", "sandboxError", None, False),
])
def test_a_failed_turn_is_the_providers_error_when_it_carries_one(message, kind, status, provider):
    """The shapes the real app-server reports (400, 401, 500 measured against the scripted provider)."""
    from openai_codex.generated.v2_all import TurnError

    from auto_research.units.runtimes.openai_codex import turn_failure

    error = TurnError.model_validate({"message": message, "codexErrorInfo": kind})
    cause, by_provider = turn_failure(error)
    assert (cause.status_code, by_provider) == (status, provider)


def test_a_failed_turn_with_a_retry_variant_carries_its_status():
    from openai_codex.generated.v2_all import TurnError

    from auto_research.units.runtimes.openai_codex import turn_failure

    error = TurnError.model_validate({"message": "exceeded retry limit, last status: 429 Too Many Requests",
                                      "codexErrorInfo": {"responseTooManyFailedAttempts": {"httpStatusCode": 429}}})
    assert turn_failure(error)[0].status_code == 429


def test_a_steer_codex_never_recorded_before_an_interrupt_is_not_claimed_kept():
    """The interrupted turn's notifications hold no item of the steer: Codex dropped it."""
    from auto_research.harness.runtime import Request, Stopped

    events, kept = _mapped([*_REQUEST, ("turn/completed", _turn_completed("interrupted"))], steer_after=_LAST)
    assert [type(e) for e in events] == [Request, Stopped] and events[1].interrupted
    assert not kept


# ── quick: the door's gate, a turn's end, the opening's media (row AO review) ───────────────


def _door_item(call_id: str, tool: str, arguments: dict | None = None) -> dict:
    """A door call as its response item carries it (the model's call)."""
    return {"type": "function_call", "namespace": "mcp__guard", "name": tool,
            "arguments": json.dumps(arguments or {}), "call_id": call_id}


def _mcp(ident: str, tool: str, arguments: dict) -> dict:
    return {"type": "mcpToolCall", "id": ident, "server": "guard", "tool": tool, "arguments": arguments,
            "status": "inProgress"}


class _Door:
    """The session's door as the gate calls it: records each call and the id it ran under."""

    tools: tuple = ()
    omit: frozenset = frozenset()

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    async def call(self, name: str, arguments: dict, call_id: str | None = None) -> tuple[str, Any]:
        from auto_research.harness.tools import ToolOutcome

        self.calls.append((name, call_id))
        return call_id or "", ToolOutcome(text="ok")


class _Codex(_Stub):
    """Codex's answers, its cleanup of an interrupt's shells failing when asked, and the input of
    each turn it is sent."""

    def __init__(self, fail_clean: bool = False) -> None:
        self.fail_clean, self.started = fail_clean, []

    def _request_raw(self, method: str, params: dict) -> dict:
        if self.fail_clean:
            raise RuntimeError("the clean failed")
        return {}

    def turn_start(self, thread: str, items: list) -> Any:
        self.started.append(items)
        return type("Started", (), {"turn": type("Turn", (), {"id": f"tu{len(self.started)}"})()})()

    def next_turn_notification(self, turn: str) -> Any:
        import time

        time.sleep(3600)  # nothing more of the turn arrives in these tests


def _gated(client: Any) -> Any:
    """A runtime around ``client`` with its gate over a recording door, as ``start`` builds them."""
    from auto_research.models.types import RoleModelConfig
    from auto_research.units.runtimes.openai_codex import CodexRuntime, _Gate

    class Unit:
        role, agent_key, monitor = "analyst", "analyst_worker_0", None
        model = type("Handle", (), {"config": RoleModelConfig(name="m", provider="openai", model=_gpt_worker_model()),
                                    "role": "analyst"})()

    runtime = CodexRuntime(Unit())
    runtime._client, runtime._thread, runtime._turn, runtime._serial = client, "th", "tu", 1
    runtime.spec = type("Spec", (), {"door": _Door()})()
    runtime._cond = asyncio.Condition()
    runtime._gate = _Gate(runtime)
    return runtime


def _drain(runtime: Any) -> list[Any]:
    events = []
    while not runtime._events.empty():
        events.append(runtime._events.get_nowait())
    return events


def test_a_call_started_in_an_ended_turn_is_no_later_turns_call():
    """A door call Codex started and never sent (its turn interrupted) is dropped at the turn's end:
    the same call in the next Codex turn runs under its own id, once the driver read its request."""
    async def go():
        runtime = _gated(_Codex())
        await runtime._on_note(_note("item/started", {"item": _mcp("old_id", "wait_for_reply", {})}))
        await runtime._on_note(_note(*_raw(_door_item("old_id", "wait_for_reply"))))
        await runtime._on_note(_note(*_done()))
        await runtime.next_event()
        waiting = asyncio.ensure_future(runtime.next_event())
        await asyncio.sleep(0)
        await runtime._on_note(_note("turn/completed", _turn_completed("interrupted")))
        await waiting
        runtime._serial, runtime._turn, runtime._ended = 2, "tu2", False  # the next Codex turn
        call = asyncio.ensure_future(runtime._gate.call("wait_for_reply", {}))
        await asyncio.sleep(0.05)
        await runtime._on_note(_note("item/started", {"item": _mcp("new_id", "wait_for_reply", {})}))
        await runtime._on_note(_note(*_raw(_door_item("new_id", "wait_for_reply"))))
        await asyncio.sleep(0.05)
        before = call.done()  # its response has not ended: no Request holds it yet
        await runtime._on_note(_note(*_done()))
        await asyncio.sleep(0.05)
        before = before or call.done()
        reading = asyncio.ensure_future(runtime.next_event())  # the driver reads the request...
        await reading
        asyncio.ensure_future(runtime.next_event())  # ...and comes back for the next event
        used, _ = await asyncio.wait_for(call, 1)
        return before, used, runtime.spec.door.calls

    before, used, calls = asyncio.run(go())
    assert not before and used == "new_id" and calls == [("wait_for_reply", "new_id")]


def test_a_door_call_waiting_for_its_item_ends_with_its_turn():
    """A door call whose ``item/started`` never came is answered as not run when its turn ends."""
    async def go():
        runtime = _gated(_Codex())
        call = asyncio.ensure_future(runtime._gate.call("list_peers", {}))
        await asyncio.sleep(0.05)
        await runtime._on_note(_note("turn/completed", _turn_completed("interrupted")))
        return await asyncio.wait_for(call, 1), runtime.spec.door.calls

    (_, outcome), calls = asyncio.run(go())
    assert outcome.is_error and "was not run" in outcome.text and calls == []


def test_an_interrupted_turn_still_stops_when_its_shells_cannot_be_cleaned():
    """The cleanup after an interrupt fails: the turn still ends ``Stopped`` (a filed turn stays
    filed), never ``Failed``."""
    from auto_research.harness.runtime import Failed, Stopped

    async def go():
        runtime = _gated(_Codex(fail_clean=True))
        await runtime._on_note(_note("turn/completed", _turn_completed("interrupted")))
        return _drain(runtime)

    events = asyncio.run(go())
    assert [type(e) for e in events] == [Stopped] and events[0].interrupted
    assert not any(isinstance(e, Failed) for e in events)


def test_a_responses_text_and_calls_are_one_request():
    """A model response's text, its shell call and its door calls (Codex 0.148+ sends parallel calls
    on) are one ``Request``, emitted at the response's end with its usage; the shell's result that
    completed while the response still streamed comes after it; no door call runs before the driver
    has read that ``Request``, then each runs under its own id."""
    from auto_research.harness.runtime import Request, ToolResult

    command = {"type": "commandExecution", "id": "c1", "command": "ls", "commandActions": [], "cwd": "/",
               "status": "inProgress"}

    async def go():
        runtime = _gated(_Codex())
        await runtime._on_note(_note(*_raw(shell_call("ls", "c1"))))
        await runtime._on_note(_note("item/started", {"item": command}))
        await runtime._on_note(_note("item/completed", {"item": {
            **command, "status": "completed", "aggregatedOutput": "a b", "exitCode": 0}}))
        await runtime._on_note(_note(*_raw({"type": "function_call_output", "call_id": "c1",
                                             "output": "Process exited with code 0\nOutput:\na b"})))
        calls = [asyncio.ensure_future(runtime._gate.call("list_peers", {})),
                 asyncio.ensure_future(runtime._gate.call("view_receipt", {"handle": "x"}))]
        await runtime._on_note(_note("item/started", {"item": _mcp("d1", "list_peers", {})}))
        await runtime._on_note(_note("item/started", {"item": _mcp("d2", "view_receipt", {"handle": "x"})}))
        for item in (_door_item("d1", "list_peers"), _door_item("d2", "view_receipt", {"handle": "x"}),
                     _said("after the calls")):
            await runtime._on_note(_note(*_raw(item)))
        await asyncio.sleep(0.05)
        early = [c.done() for c in calls]
        await runtime._on_note(_note(*_done(_RESPONSE_USAGE)))
        await runtime._on_note(_note("thread/tokenUsage/updated", _USAGE))
        await asyncio.sleep(0.05)
        before_read = [c.done() for c in calls]
        events = [await runtime.next_event(), await runtime.next_event()]
        asyncio.ensure_future(runtime.next_event())  # the driver comes back for the next event
        await asyncio.wait_for(asyncio.gather(*calls), 1)
        return early, before_read, events, runtime.spec.door.calls

    early, before_read, events, door = asyncio.run(go())
    assert not any(early) and not any(before_read)
    request, result = events
    assert isinstance(request, Request) and isinstance(result, ToolResult) and result.call_id == "c1"
    assert result.text.endswith("a b")  # the output the model read
    assert [(c.id, c.name) for c in request.response.tool_calls] == [
        ("c1", "commandExecution"), ("d1", "list_peers"), ("d2", "view_receipt")]
    assert request.response.tool_calls[0].arguments == {"command": "ls"}
    assert request.response.content == "after the calls"
    usage = request.response.usage
    assert (usage.input_tokens, usage.cache_read_tokens, usage.output_tokens) == (6, 4, 2)
    assert sorted(door) == [("list_peers", "d1"), ("view_receipt", "d2")]


def test_the_earlier_conversations_media_go_with_the_opening_message(tmp_path):
    """A fresh session's history carries a figure: it reaches Codex with the opening message, as an
    image through the sanitiser, once."""
    import hashlib
    from datetime import UTC, datetime

    from auto_research.models.types import ModelMessage
    from auto_research.schemas import FigureRef
    from auto_research.units.runtimes.openai_codex import _media

    path = tmp_path / "plot.png"
    path.write_bytes(_png_bytes())
    figure = FigureRef(path=path, caption="the plot", mime_type="image/png", produced_by="t",
                       created_at=datetime.now(UTC), sha256=hashlib.sha256(path.read_bytes()).hexdigest())

    async def go():
        client = _Codex()
        runtime = _gated(client)
        runtime._media = _media([ModelMessage(role="user", content="earlier", figures=[figure])])
        await runtime.send(ModelMessage(role="user", content="the task"))
        runtime._pump.cancel()
        await runtime.send(ModelMessage(role="user", content="a nudge"))
        runtime._pump.cancel()
        return client.started

    first, second = asyncio.run(go())
    assert [i["type"] for i in first] == ["text", "image"] and first[1]["url"].startswith("data:image/png;base64,")
    assert [i["type"] for i in second] == ["text"]


def _png_bytes() -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(out, format="PNG")
    return out.getvalue()


def test_a_unit_on_codex_reads_its_tool_name_note_after_the_conventions():
    """Ruling (b): a unit whose member names openai-codex reads ``prompts/runtime_openai-codex.md``
    between ``conventions.md`` and its role's prompt; the note names Codex's real tools."""
    from auto_research.agents.prompts import prompts_dir, render_channel, render_note
    from auto_research.agents.roles import AnalystAgent
    from auto_research.units.definitions import definition_of
    from auto_research.units.runtimes import note_tools
    from tests.seats import seat, seated

    # Rendered for the tools the worker holds (re-review item 5).
    note = render_note((prompts_dir() / "runtime_openai-codex.md").read_text(encoding="utf-8").strip(),
                       note_tools(definition_of("analyst")))
    conventions = render_channel((prompts_dir() / "conventions.md").read_text(encoding="utf-8")).strip()  # every channel tool held
    with seated(analyst=seat("openai", _gpt_worker_model(), harness="openai-codex")):
        prompt = AnalystAgent().prompt
    assert prompt.index(conventions) < prompt.index(note)
    assert "`exec_command`" in note and "`guard`" in note and "apply_patch" not in note


def test_the_codex_gate_lists_the_librarians_own_web_fetch():
    """Docs review (step 3): the MCP listing Codex reads (``_Gate.omit``) is the turn's door's omit
    alone, and the runtime omits only the unit's basic tools, so the librarian keeps its literature
    ``web_fetch`` on Codex as on Claude."""
    from auto_research.models.types import RoleModelConfig
    from auto_research.units.definitions import definition_of
    from auto_research.units.runtimes import basic_tools
    from auto_research.units.runtimes.openai_codex import CodexRuntime, _Gate

    for role in ("librarian_io", "analyst"):
        definition = definition_of(role)

        class Unit:
            agent_key, monitor = role, None
            model = type("Handle", (), {"config": RoleModelConfig(
                name="m", provider="openai", model=_gpt_worker_model()), "role": role})()

        Unit.definition = definition
        runtime = CodexRuntime(Unit())
        door_omit = frozenset(runtime.omit) & basic_tools(definition)
        runtime.spec = type("Spec", (), {"door": type("D", (), {"omit": door_omit, "tools": None})()})()
        assert _Gate(runtime).omit == door_omit == basic_tools(definition)
        if role == "librarian_io":
            assert "web_fetch" not in _Gate(runtime).omit
        else:
            assert "read_file" in _Gate(runtime).omit


def test_codexs_hosted_web_search_is_held_only_by_a_unit_with_web_and_network():
    """Step 5 (G1): the hosted search stands for the ``web`` tool set, so a unit gets it only when it
    holds that set and its reach has network; the session's config and the tools the ledger records
    follow."""
    from auto_research.models.types import RoleModelConfig
    from auto_research.units.definitions import definition_of
    from auto_research.units.runtimes.openai_codex import CodexRuntime, _config, _web_search

    worker = definition_of("analyst")
    sealed = worker.model_copy(update={"reach": worker.reach.model_copy(update={"network": False})})
    held = {"analyst": True, "librarian_io": False, "sealed": False}
    for name, definition in (("analyst", worker), ("librarian_io", definition_of("librarian_io")),
                             ("sealed", sealed)):
        assert _web_search(definition) is held[name], name

        class Unit:
            agent_key, monitor = name, None
            model = type("Handle", (), {"config": RoleModelConfig(
                name="m", provider="openai", model=_gpt_worker_model()), "role": name})()

        Unit.definition = definition
        names = {d["name"] for d in CodexRuntime(Unit()).definitions}
        assert ("webSearch" in names) is held[name], name
        config = _config(Unit.model.config, url="http://x", token_env="T", timeout_s=1, web=_web_search(definition))
        assert config["web_search"] == ("live" if held[name] else "disabled")


@pytest.mark.slow
def test_a_librarian_on_codex_is_sent_no_hosted_web_search(tmp_path):
    """The librarian holds no ``web`` tool set (its literature tools are its web): the request Codex
    sends for it carries no hosted ``web_search`` tool, while the worker's does (above)."""
    script = [*filing("librarian")]

    async def body(run, fake, driver):
        return await run.turn("librarian", []), list(fake.requests)

    async def go():
        fake = FakeResponses(script)
        url = await fake.start()
        try:
            async with open_run(tmp_path) as run:
                driver = on_codex(run, url, role="librarian")
                try:
                    return await body(run, fake, driver)
                finally:
                    await driver.close()
        finally:
            await fake.aclose()

    turn, requests = asyncio.run(go())
    assert requests, turn.error
    assert not [t for t in requests[0]["tools"] if t["type"] == "web_search"], requests[0]["tools"]


# ── row AUTH: a session on the ChatGPT login fails over to the key at the door ──────────────


class _LoginGate(FakeResponses):
    """The provider network as it answers a ChatGPT login at its usage limit: a request bearing the
    login's access token is refused with HTTP 429 ``usage_limit_reached`` (verified against Codex
    0.171: reported as ``codexErrorInfo: usageLimitExceeded``; a ChatGPT login addresses the member's
    ``openai_base_url`` at ``/responses`` with ``Authorization: Bearer <access token>``); a request
    bearing the API key is answered from the script. ``auths`` records which credential each request
    carried. ``refuse_from``: the login's first request refused (1-based; the ones before it are
    answered from the script, so a refusal lands mid-turn)."""

    def __init__(self, script: list[Any], access_token: str, refuse_from: int = 1) -> None:
        super().__init__(script)
        self.access_token = access_token
        self.refuse_from = refuse_from
        self.auths: list[str] = []

    async def _responses(self, request: Any) -> Any:
        import time

        from starlette.responses import JSONResponse

        on_login = self.access_token in request.headers.get("authorization", "")
        self.auths.append("login" if on_login else "key")
        if on_login and self.auths.count("login") >= self.refuse_from:
            # With the backend's rate-limit headers, which Codex reads into ``account/rateLimits/updated``
            # (codex-rs 0.171: ``x-codex-primary-used-percent``, ``-reset-at``, ``-window-minutes``); the
            # failed turn's message names the reset only as a local clock time.
            resets = int(time.time()) + 3600
            return JSONResponse({"error": {"type": "usage_limit_reached", "message": "You've hit your usage limit.",
                                           "plan_type": "plus", "resets_at": resets}},
                                status_code=429, headers={"x-codex-primary-used-percent": "100",
                                                          "x-codex-primary-window-minutes": "300",
                                                          "x-codex-primary-reset-at": str(resets)})
        return await super()._responses(request)


@pytest.mark.slow
def test_a_codex_login_at_its_usage_limit_fails_over_to_the_key_and_the_turn_files(tmp_path, monkeypatch):
    """Main's rule 9 and ruling (B): the session goes on in a new app-server on the key (Codex 0.171
    refuses ``account/login/start apiKey`` under ``forced_login_method="chatgpt"``), the turn is told
    once and goes on, and the ledger names the switch; no token or key reaches it. The login and the
    key are set once the run is open: the run owns its runtime dir and replaces the provider keys
    with stand-ins (W4)."""
    from auto_research.models import keys
    from tests.test_harness_login import codex_auth

    auth = codex_auth()
    monkeypatch.setenv("OPENAI_API_KEY", "")  # the process's own value, put back at teardown

    async def go():
        fake = _LoginGate(filing(), auth["tokens"]["access_token"], refuse_from=2)
        url = await fake.start()
        try:
            async with open_run(tmp_path / "run") as run:
                # Review #5: the login's first request runs a toolkit call (a receipt minted), its
                # second is refused, so the switch lands mid-turn.
                from tests.invariants.drivers import STORE_RECORD

                fake.script.insert(0, [door_call("research_toolkit_demo_utils_band_pa_summary",
                                                 {"csv_path": str(run.product), "src": dict(STORE_RECORD)},
                                                 "call_tool")])
                from auto_research.models.logins import codex_login_home

                login = codex_login_home() / "auth.json"  # the run's runtime dir's
                login.parent.mkdir(parents=True)
                login.write_text(json.dumps(auth), encoding="utf-8")
                monkeypatch.setenv("OPENAI_API_KEY", "sk-oai-key")
                keys.reset_pools()
                driver = on_codex(run, url)
                try:
                    turn = await run.turn("worker", [])
                finally:
                    await driver.close()
                return turn, fake, run.ledger_events(), run.receipts.receipts(
                    source=run.source("worker"), kind="result")
        finally:
            await fake.aclose()

    try:
        turn, fake, ledger, receipts = asyncio.run(go())
    finally:
        keys.reset_pools()
    assert turn.filed and turn.error is None, turn.error
    assert fake.auths[:2] == ["login", "login"] and fake.auths[-1] == "key", fake.auths
    calls = [e["data"]["tool"] for e in ledger if e["event"].endswith(".tool_call")]
    assert calls.count("research_toolkit_demo_utils_band_pa_summary") == 1 and len(receipts) == 1
    (failover,) = [e["data"] for e in ledger if e["event"].endswith("auth.failover")]
    assert (failover["from"], failover["to"], failover["reason"]) == ("login", "primary", "usage_limit")
    assert failover["runtime"] == "openai-codex" and failover["resets_at"]
    from auto_research.harness.driven import FAILOVER_NOTICE
    assert any(FAILOVER_NOTICE in json.dumps(body) for body in fake.requests)
    opened = [e["data"] for e in ledger if e["event"].endswith("session.open")]
    assert opened[0].get("credential") == "login" and opened[0].get("billed") == "subscription"
    text = json.dumps(ledger)
    assert auth["tokens"]["refresh_token"] not in text and "sk-oai-key" not in text

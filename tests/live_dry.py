"""Dry run of the live cells: each cell runs its own setup on production wiring up to its first
request off this machine, which is refused, so nothing is spent (row LF, 2026-11-23).

    pytest tests/test_live_blue_lead.py --live -p tests.live_dry -s
    pytest tests/test_live_*.py --live -p tests.live_dry -q        # every cell

**What it proves.** A live cell that is stale against production's wiring fails at setup before any
model call, at no cost, and a paid rerun is the first place it shows. Loaded as a plugin, this
module lets every cell run as written (its seats, its run folder, its store, its jail, its wiring)
and refuses the first connection to any host that is not this machine. A cell that gets there
reaches its first model call; one that fails earlier fails here exactly as it would live.

**The double sits at the network boundary, outside the code under test.** ``socket.socket.connect``
refuses a non-loopback address by raising :class:`FirstRequest`, a ``BaseException`` so no
provider retry, containment or ``except Exception`` reads it as a provider error; every in-process
client (httpx, requests, aiohttp, botocore) connects through it. The agent runtimes that call their
model from a process of their own (``claude-agent-sdk``, ``openai-codex`` units; the coder's author
harnesses) are refused where our side first sends the process a model turn (``send`` /
``drive``), after their process started in its jail. Loopback stays open: the local store, its
Postgres, the door. Preflight's one paid check (``member_media``) is passed over, so a cell that
enters through ``run_research`` reaches its units' first model call (and any check named in
``AUTO_RESEARCH_LIVE_DRY_PASS``, e.g. ``toolkit_test_data`` on a host without the test data); a detached backend
(``run_research_nohup``) starts with this module installed, its refusals read back by the test.

The report: a test that reached a refused request is reported passed, with its first refused
request (``model`` when it came from a provider adapter's call or a runtime's turn, else
``network`` and the host, the unit that made it when one did); every other test keeps its own
outcome. One JSON line per test goes to ``logs/dev/lf/dry/<stamp>.jsonl`` and a summary is printed
at the end. A cell of several stages (honest workers, then the red reviewer that reads them) is
proven to its first stage's model call only: a later stage needs a model's answer to start.
"""

from __future__ import annotations

import contextvars
import functools
import ipaddress
import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
LOG_DIR = REPO / "logs" / "dev" / "lf" / "dry"
#: Where a detached backend (``graph.detached``) writes its refused requests for this process to read.
HITS_ENV = "AUTO_RESEARCH_LIVE_DRY_HITS"
#: Preflight checks passed over besides ``member_media`` (comma-separated names), for a host that
#: lacks what a check asks for and a cell whose setup past preflight is to be proven anyway.
PASS_ENV = "AUTO_RESEARCH_LIVE_DRY_PASS"


class FirstRequest(BaseException):
    """A request off this machine, refused by the dry run (never an ``Exception``)."""


#: The refused requests of the running test, in order.
_HITS: list[dict[str, Any]] = []
#: Every test's line, for the summary.
_LINES: list[dict[str, Any]] = []
#: Hostnames by resolved address, so a refusal names the host and not only its IP.
_NAMES: dict[str, str] = {}
#: Set while a provider adapter's ``call`` runs: a refused connection under it is a model call.
_MODEL: contextvars.ContextVar[str | None] = contextvars.ContextVar("dry_model_call", default=None)


def _refuse(kind: str, where: str) -> None:
    hit = {"kind": kind, "where": where, "t": time.time(), "pid": os.getpid()}
    _HITS.append(hit)
    if os.environ.get(HITS_ENV):
        with open(os.environ[HITS_ENV], "a", encoding="utf-8") as out:
            out.write(json.dumps(hit) + "\n")
    raise FirstRequest(f"dry run: {kind} request refused ({where})")


def _loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return host == "localhost"


def _install() -> None:
    # litellm's price map is read from its bundled copy, not fetched (a pricing source, no request).
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_getaddrinfo = socket.getaddrinfo

    def _check(sock: socket.socket, address: Any) -> None:
        if sock.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple):
            host = str(address[0])
            if not _loopback(host):
                model = _MODEL.get()
                name = _NAMES.get(host, host)
                _refuse("model" if model else "network", f"{model} → {name}" if model else name)

    def connect(self: socket.socket, address: Any) -> None:
        _check(self, address)
        return original_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        _check(self, address)
        return original_connect_ex(self, address)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        answers = original_getaddrinfo(host, *args, **kwargs)
        if isinstance(host, (str, bytes)):
            name = host.decode() if isinstance(host, bytes) else host
            for answer in answers:
                _NAMES.setdefault(str(answer[4][0]), name)
        return answers

    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]
    socket.getaddrinfo = getaddrinfo  # type: ignore[assignment]

    # Provider adapters: label what they connect for (their own code still runs to the socket).
    from auto_research.models.providers.anthropic import AnthropicProvider
    from auto_research.models.providers._responses import ResponsesProvider
    from auto_research.models.providers.google import GoogleProvider

    for cls in (AnthropicProvider, ResponsesProvider, GoogleProvider):
        _label_calls(cls)

    # Runtimes whose model call leaves from a process of their own: refused at our first send.
    from auto_research.sandbox.coder.claude_sdk import ClaudeSdkBackend
    from auto_research.sandbox.coder.codex_sdk import CodexBackend
    from auto_research.units.runtimes.claude_agent_sdk import ClaudeAgentRuntime
    from auto_research.units.runtimes.openai_codex import CodexRuntime

    for cls, method in ((ClaudeAgentRuntime, "send"), (CodexRuntime, "send"),
                        (ClaudeSdkBackend, "send"), (CodexBackend, "send")):
        _refuse_turns(cls, method)

    # A cell driving the Claude Agent SDK itself: its CLI starts, its first query is refused.
    import claude_agent_sdk

    _refuse_turns(claude_agent_sdk.ClaudeSDKClient, "query")

    async def query(*_args: Any, **_kwargs: Any) -> Any:
        _refuse("model", "claude_agent_sdk.query")
        yield  # an async generator, as the SDK's

    claude_agent_sdk.query = query

    # Preflight's one paid check (``member_media``: a tiny image and PDF to every chat member) is
    # passed over, so a cell entering through ``run_research`` reaches its units' first model call;
    # so is every check named in ``AUTO_RESEARCH_LIVE_DRY_PASS`` (a host's missing test data, say).
    from auto_research.preflight import Preflight

    passed = {"member_media", *filter(None, os.environ.get(PASS_ENV, "").split(","))}
    register = Preflight.register

    def register_dry(self: Any, name: str, check: Any) -> Any:
        if name not in passed:
            return register(self, name, check)

        async def passed_over() -> None:
            return None

        register(self, name, passed_over)
        return check

    Preflight.register = register_dry  # type: ignore[method-assign]

    # A detached backend (``run_research_nohup``) is a process of its own: it starts dry too.
    from auto_research.graph import detached

    spawn = detached._spawn_orphaned

    def spawn_dry(argv: list[str], log_path: Path, env: dict[str, str] | None = None) -> int:
        if argv[1:3] == ["-m", "auto_research"]:
            argv = [argv[0], "-c", _CHILD, *argv[3:]]
        return spawn(argv, log_path, env)

    detached._spawn_orphaned = spawn_dry


#: The backend's entry, dry: this module installed, then ``python -m auto_research`` with its argv.
_CHILD = (f"import sys, runpy; sys.path.insert(0, {str(REPO)!r}); import tests.live_dry as d; d._install(); "
          "sys.argv[0] = 'auto_research'; runpy.run_module('auto_research', run_name='__main__')")


def _label_calls(cls: type) -> None:
    original = cls.call

    async def call(self: Any, *args: Any, **kwargs: Any) -> Any:
        token = _MODEL.set(f"{cls.__name__} for {_calling_unit()}")
        try:
            return await original(self, *args, **kwargs)
        finally:
            _MODEL.reset(token)

    cls.call = call  # type: ignore[method-assign]


def _calling_unit() -> str:
    """The instance (``agent_key``) whose turn made this call, read off the stack; else ``?``."""
    frame = sys._getframe(1)
    while frame is not None:
        key = getattr(frame.f_locals.get("self"), "agent_key", None)
        if isinstance(key, str) and key:
            return key
        frame = frame.f_back
    return "?"


def _refuse_turns(cls: type, method: str) -> None:
    # Wrapped, so it keeps the method's signature: a coding pipeline is checked against its contract's
    # endpoints when its session is built (``coder.backend.conformance_problems``), before any turn.
    @functools.wraps(getattr(cls, method))
    async def refused(self: Any, *_args: Any, **_kwargs: Any) -> Any:
        _refuse("model", f"{cls.__name__}.{method}")

    setattr(cls, method, refused)


def _chain(exc: BaseException | None) -> list[BaseException]:
    seen: list[BaseException] = []
    stack = [exc]
    while stack:
        item = stack.pop()
        if item is None or any(item is s for s in seen):
            continue
        seen.append(item)
        stack.extend([item.__cause__, item.__context__, *getattr(item, "exceptions", ())])
    return seen


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.environ[HITS_ENV] = str(LOG_DIR / f".hits-{os.getpid()}.jsonl")
    _install()


def pytest_runtest_logstart(nodeid: str, location: Any) -> None:
    _HITS.clear()
    Path(os.environ[HITS_ENV]).unlink(missing_ok=True)


def _child_hits() -> list[dict[str, Any]]:
    """The refused requests of processes this test started (a detached backend), after its own."""
    path = Path(os.environ[HITS_ENV])
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return [row for row in rows if row.get("pid") != os.getpid()]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo) -> Any:
    outcome = yield
    report = outcome.get_result()
    if report.when == "setup" and report.skipped:
        _LINES.append({"test": item.nodeid, "result": "skipped", "reason": str(report.longrepr[-1])
                       if isinstance(report.longrepr, tuple) else str(report.longrepr)})
        return
    if report.when != "call" and not (report.when == "setup" and report.failed):
        return
    raised = call.excinfo.value if call.excinfo is not None else None
    others = [e for e in _chain(raised) if not isinstance(e, (FirstRequest, BaseExceptionGroup))]
    line: dict[str, Any] = {"test": item.nodeid, "phase": report.when}
    _HITS.extend(_child_hits())
    if _HITS:
        line.update(result="reached", first=_HITS[0], refused=len(_HITS))
        if raised is not None and not isinstance(raised, FirstRequest):
            leaves = [e for e in others if not getattr(e, "exceptions", None)]
            line["then"] = [f"{type(e).__name__}: {str(e)[:300]}" for e in (leaves or [raised])[:4]]
        report.outcome = "passed"
        report.longrepr = None
        report.sections.append(("dry run", json.dumps(line, default=str)))
    else:
        line.update(result="failed before any request" if report.failed else report.outcome)
        if raised is not None:
            line["error"] = f"{type(raised).__name__}: {str(raised)[:500]}"
            line["causes"] = [f"{type(e).__name__}: {str(e)[:200]}" for e in others[1:4]]
    _LINES.append(line)


def pytest_terminal_summary(terminalreporter: Any) -> None:
    Path(os.environ[HITS_ENV]).unlink(missing_ok=True)
    if not _LINES:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(line, default=str) + "\n" for line in _LINES))
    terminalreporter.section("live dry run")
    for line in _LINES:
        detail = line.get("first", {}).get("where") or line.get("error") or line.get("reason", "")
        terminalreporter.line(f"{line['result']:<26} {line['test']}  {str(detail)[:160]}")
    terminalreporter.line(f"written: {path}")

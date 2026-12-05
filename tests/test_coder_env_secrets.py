"""Only the member's own variables reach an author harness; no store admin secret reaches a unit's
process (no LLM, no live call).

The orchestrator holds every ``.env`` key and the stores' admin secrets (``stores[].admin_env``) in its
own environment, and both author SDKs start their CLI from that environment overlaid with the
options' ``env``. The jail launcher keeps only the pass-list (``agent_env.agent_env_names``). The
quick tests drive the harness's own env-building function (``claude_sdk._build_options``,
``CodexBackend._build_client``) and the SDK's own spawn, with ``bwrap`` replaced by a script recording
the environment it was started with; the slow test runs the real jail.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from auto_research.config_paths import CONFIG_DIR_ENV
from auto_research.models.types import RoleModelConfig
from auto_research.store import config as store_config
from auto_research.toolkit_contract import ToolkitContract

SECRETS = {"T5_S3_KEY": "admin-key-id", "T5_S3_SECRET": "admin-secret-value", "T5_PG_PASSWORD": "pg-admin-pass"}


@pytest.fixture
def secrets_held(tmp_path, monkeypatch):
    """A declared store whose admin secrets this process holds, as the orchestrator does."""
    config = tmp_path / "config"
    config.mkdir()
    (config / "orchestration.yaml").write_text(yaml.safe_dump({"stores": [{
        "name": "db", "kind": "remote", "endpoint": "http://127.0.0.1:1", "buckets": ["data"],
        "catalog_dsn": "host=127.0.0.1 dbname=db user=ar_admin",
        "admin_env": {"s3_access_key": "T5_S3_KEY", "s3_secret_key": "T5_S3_SECRET",
                      "catalog_password": "T5_PG_PASSWORD"}}]}))
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    store_config.reset()
    yield
    store_config.reset()


def test_the_admin_variable_names_come_from_every_declared_store(secrets_held):
    assert store_config.admin_env_names() == frozenset(SECRETS)
    assert store_config.without_admin_secrets({"A": "1", **SECRETS}) == {"A": "1"}


# ── the pass-list: only the member's own variables reach an author harness (L1e) ───────────────

#: Variables this process holds that no author may see: a sentinel, other vendors' keys, the human
#: channel's and tracing's tokens, the member vendor's own fallback slot.
FOREIGN = {"AR_SENTINEL_TOKEN": "sentinel-value", "TELEGRAM_BOT_TOKEN": "tg-value",
           "LANGSMITH_API_KEY": "ls-value", "TAVILY_API_KEY": "tv-value", "GOOGLE_API_KEY": "g-value",
           "VSCODE_PID": "42"}

#: What a jail sets itself, so what the SDK set under that name need not pass: bwrap sets ``PWD`` to
#: the directory it starts in (and ``HOME`` to the jail's home).
_JAIL_SETS = {"PWD", "HOME"}


def _claude_member(key_env: str | None = None):
    return RoleModelConfig(name="c", provider="anthropic", model="claude-sonnet-5", harness="claude-agent-sdk",
                           key_env=key_env)


def _codex_member():
    return RoleModelConfig(name="d", provider="deepseek", model="deepseek-flash", harness="openai-codex",
                           base_url="https://api.deepseek.com/")


@pytest.fixture
def parent_env(secrets_held, monkeypatch):
    """This process as a run holds it: the store's admin secrets (``secrets_held``) and every
    foreign key; a fresh key pool reads it."""
    from auto_research.models import keys

    for name, value in FOREIGN.items():
        monkeypatch.setenv(name, value)
    keys.reset_pools()
    yield
    keys.reset_pools()


@pytest.fixture
def fake_bwrap(tmp_path, monkeypatch):
    """``bwrap`` replaced by a script writing the environment it was started with: the kernel jail
    lies outside what these tests drive (the SDK's spawn and our launcher script are real)."""
    import sys

    from auto_research.sandbox import jail

    out = tmp_path / "child.env"
    script = tmp_path / "fakebin" / "bwrap"
    script.parent.mkdir()
    script.write_text(f"#!{sys.executable} -I\nimport os\n"
                      f"open({str(out)!r}, 'wb').write(b'\\0'.join(k + b'=' + v for k, v in os.environb.items()))\n")
    script.chmod(0o755)
    monkeypatch.setattr(jail, "bwrap_path", lambda: str(script))
    return out


@pytest.fixture
def sdk_spawns(monkeypatch):
    """The environment each SDK starts its child with, recorded at the SDK's own spawn call (the
    Claude transport's ``anyio.open_process``, the Codex client's ``subprocess.Popen``) and passed
    on unchanged. The parent's own ``CLAUDE*`` variables (this suite may run under Claude Code) are
    removed, so a variable the SDK sets is told apart from one it inherited."""
    import os
    import subprocess
    import types

    import anyio
    from openai_codex import client as codex_client

    for name in [n for n in os.environ if n.startswith("CLAUDE")]:
        monkeypatch.delenv(name)
    seen: list[dict[str, str]] = []
    real_open = anyio.open_process

    async def open_process(*args, **kwargs):
        seen.append(dict(kwargs.get("env") or {}))
        return await real_open(*args, **kwargs)

    def popen(*args, **kwargs):
        seen.append(dict(kwargs.get("env") or {}))
        return subprocess.Popen(*args, **kwargs)

    monkeypatch.setattr(anyio, "open_process", open_process)
    monkeypatch.setattr(codex_client, "subprocess", types.SimpleNamespace(**{**vars(subprocess), "Popen": popen}))
    return seen


def _read_child(out: Path) -> dict[str, str]:
    import time

    deadline = time.monotonic() + 20
    while not out.is_file() or not out.read_bytes():
        assert time.monotonic() < deadline, "the launcher never reached bwrap"
        time.sleep(0.05)
    time.sleep(0.05)  # the one write has landed
    return dict(entry.decode().partition("=")[::2] for entry in out.read_bytes().split(b"\0") if entry)


def _spawn_claude(options, out: Path) -> dict[str, str]:
    """The Claude SDK's own transport spawning ``options.cli_path``; what its ``bwrap`` started with."""
    import asyncio

    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    async def spawn() -> None:
        transport = SubprocessCLITransport(prompt="", options=options)
        await transport.connect()
        try:
            await asyncio.to_thread(_read_child, out)
        finally:
            await transport.close()

    asyncio.run(spawn())
    return _read_child(out)


class _StubCodex:
    """What the backend talks to after the real client spawned and recorded its child."""

    def start(self): pass
    def initialize(self): pass
    def account_login_start(self, params): pass
    def close(self): pass

    def thread_start(self, params):
        import types

        return types.SimpleNamespace(thread=types.SimpleNamespace(id="thread"))

    # The first turn, which the program runs on its task at start: it completes at once.
    def turn_start(self, thread_id, message):
        import types

        return types.SimpleNamespace(turn=types.SimpleNamespace(id="turn"))

    def register_turn_notifications(self, turn_id): pass
    def unregister_turn_notifications(self, turn_id): pass

    def next_turn_notification(self, turn_id):
        import types

        return types.SimpleNamespace(method="turn/completed", payload=types.SimpleNamespace(
            turn=types.SimpleNamespace(status="completed", error=None)))


def _spawning_codex_factory(out: Path, captured: dict):
    """A ``client_factory`` whose real ``CodexClient`` spawns the backend's ``codex_bin`` and is
    closed once its ``bwrap`` recorded; the backend then talks to a stub."""
    from openai_codex.client import CodexClient

    def factory(config, approve):
        captured["env"] = dict(config.env or {})
        real = CodexClient(config=config, approval_handler=approve)
        real.start()
        try:
            _read_child(out)
        finally:
            real.close()
        return _StubCodex()

    return factory


def _claude_child(tmp_path, out: Path, env: dict[str, str] | None,
                  member=None) -> tuple[dict[str, str], tuple[str, ...]]:
    """The environment the Claude author's ``bwrap`` starts with: ``_build_options`` (production),
    then the SDK's own transport spawning ``cli_path``."""
    from auto_research.sandbox.agent_env import agent_env_names
    from auto_research.sandbox.coder.claude_sdk import _build_options

    member = member or _claude_member()
    options = _build_options(worktree=tmp_path, member=member, system_prompt="p",
                             escalation_server={"type": "stdio", "command": "true"}, max_turns=1,
                             worktree_base=tmp_path / "authoring", env=env)
    return _spawn_claude(options, out), agent_env_names(member, options.env)


def _codex_child(tmp_path, out: Path, env: dict[str, str] | None,
                 member=None) -> tuple[dict[str, str], tuple[str, ...]]:
    """The environment the Codex author's ``bwrap`` starts with: ``CodexBackend._build_client``
    (production), the SDK's own client spawning ``codex_bin``."""
    from auto_research.sandbox.agent_env import agent_env_names
    from auto_research.sandbox.coder.codex_sdk import CodexBackend

    member = member or _codex_member()
    captured: dict = {}
    backend = CodexBackend(member=member, worktree=tmp_path, system_prompt="p", env=env, codex_bin="/usr/bin/true",
                           client_factory=_spawning_codex_factory(out, captured))
    backend._build_client()
    return _read_child(out), agent_env_names(member, captured["env"])


def _assert_only_the_pass_list(child: dict[str, str], pass_env: tuple[str, ...]) -> None:
    assert set(child) <= set(pass_env), sorted(set(child) - set(pass_env))
    for name in (*FOREIGN, *SECRETS):
        assert name not in child, name


def _assert_the_sdk_variables_arrive(spawned: dict[str, str], overlay: dict[str, str], child: dict[str, str]) -> set:
    """Every variable the SDK itself set for its child (not inherited, not the backend's overlay)
    reaches the CLI, but what the jail sets itself. Returns those names."""
    import os

    added = {name for name, value in spawned.items() if name not in overlay and os.environ.get(name) != value}
    for name in added - _JAIL_SETS:
        assert child.get(name) == spawned[name], f"{name}, set by the SDK, never reached its CLI"
    return added


def test_the_pass_list_names_the_member_key_and_never_a_fallback_slot():
    from auto_research.sandbox.agent_env import agent_env_names

    claude = agent_env_names(_claude_member())
    assert {"ANTHROPIC_API_KEY", "CLAUDE_CODE_ENTRYPOINT", "PATH", "HOME", "SSL_CERT_FILE"} <= set(claude)
    assert "ANTHROPIC_API_KEY_FALLBACK" not in claude and "CODEX_HOME" not in claude
    codex = agent_env_names(_codex_member(), ["AR_ESCALATION_TOKEN", "BASH_FUNC_x%%"])
    assert {"DEEPSEEK_API_KEY", "CODEX_HOME", "AR_ESCALATION_TOKEN", "CODEX_CA_CERTIFICATE"} <= set(codex)
    assert "BASH_FUNC_x%%" not in codex and "ANTHROPIC_API_KEY" not in codex
    planned = RoleModelConfig(name="z", provider="zai", model="glm-5.3", harness="openai-codex",
                              base_url="https://api.z.ai/api/v1", key_env="ZAI_PLAN_KEY")
    assert "ZAI_PLAN_KEY" in agent_env_names(planned) and "ZAI_API_KEY" not in agent_env_names(planned)


@pytest.mark.parametrize("harness", ["claude-agent-sdk", "openai-codex"])
def test_an_author_the_flow_builds_keeps_its_own_variables_and_nothing_foreign(
        parent_env, fake_bwrap, sdk_spawns, tmp_path, monkeypatch, harness):
    """End to end through the run path: ``merge_flow._build_backend`` (the author environment
    ``_author_env`` builds, here its fallback with the candidate environments' ``active/bin``), the
    backend's own start (Codex: ``connect`` with a real escalation server, the one route its bearer
    token takes into the jail), the SDK's own spawn, our launcher."""
    import asyncio

    from auto_research.sandbox.agent_env import agent_env_names
    from auto_research.sandbox.coder.env_tools import CandidateEnvs
    from auto_research.sandbox.merge_flow import _build_backend

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-own")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-own")
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")
    tree = tmp_path / "tree"
    tree.mkdir()
    env_tools = CandidateEnvs(tree, tmp_path / "authoring" / "envs_cand")

    async def ask(*_a, **_k) -> str:
        return ""

    captured: dict = {}
    member = _claude_member() if harness == "claude-agent-sdk" else _codex_member()
    backend = _build_backend(
        member=member, worktree=tree, toolkit_root=tree, worktree_base=tmp_path / "authoring", system_prompt="p",
        ask_lead=ask, ask_human=ask, max_turns=1, monitor=None,
        sdk_client_factory=lambda options: captured.setdefault("options", options), env_tools=env_tools,
        # This configuration declares no toolkit: the session's target, stated (its default
        # environment does not resolve, so the author keeps the activation-less environment).
        target=ToolkitContract(name="research_toolkit", root=tree, template_package="demo_utils",
                               authoring_branch="ai", default_env="demo"))
    if harness == "claude-agent-sdk":
        child = _spawn_claude(captured["options"], fake_bwrap)
        overlay = dict(captured["options"].env)
        assert child["ANTHROPIC_API_KEY"] == "sk-ant-own"
    else:
        backend._client_factory = _spawning_codex_factory(fake_bwrap, captured)

        async def start() -> tuple[str, str]:
            await backend.start("the task")
            try:
                return backend._escalation.token_env, backend._escalation.token
            finally:
                await backend.stop()

        token_env, token = asyncio.run(start())
        child, overlay = _read_child(fake_bwrap), captured["env"]
        assert child.get(token_env) == token, "the escalation token never reached the app-server"
        assert child["DEEPSEEK_API_KEY"] == "ds-own" and "ANTHROPIC_API_KEY" not in child
    _assert_only_the_pass_list(child, agent_env_names(member, overlay))
    assert child["PATH"].startswith(f"{env_tools.active_bin}:")
    added = _assert_the_sdk_variables_arrive(sdk_spawns[-1], overlay, child)
    if harness == "claude-agent-sdk":
        assert "CLAUDE_AGENT_SDK_VERSION" in added  # the recording sees what the SDK sets


def test_the_claude_author_keeps_its_key_and_nothing_foreign(parent_env, fake_bwrap, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-own")
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")
    child, pass_env = _claude_child(tmp_path, fake_bwrap, {"PATH": "/usr/bin", "HEADAS": "/opt/heasoft"})
    _assert_only_the_pass_list(child, pass_env)
    assert child["ANTHROPIC_API_KEY"] == "sk-ant-own"
    assert child["HEADAS"] == "/opt/heasoft" and child["CLAUDE_CODE_ENTRYPOINT"] == "sdk-py"
    assert "CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK" not in child


def test_the_claude_author_gets_the_fallback_key_under_its_own_name(parent_env, fake_bwrap, tmp_path, monkeypatch):
    """This machine's layout: the primary empty, the fallback the pool's only key."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY_FALLBACK", "sk-ant-fallback")
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")
    child, pass_env = _claude_child(tmp_path, fake_bwrap, None)
    _assert_only_the_pass_list(child, pass_env)
    assert child["ANTHROPIC_API_KEY"] == "sk-ant-fallback"
    assert "ANTHROPIC_API_KEY_FALLBACK" not in child


def test_a_claude_member_naming_its_own_key_variable_authenticates_with_it(
        parent_env, fake_bwrap, tmp_path, monkeypatch):
    """The CLI reads only ``ANTHROPIC_API_KEY``: a member's ``key_env`` is copied into it."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-other")
    monkeypatch.setenv("ANTHROPIC_API_KEY_TEAM", "sk-ant-team")
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")
    member = _claude_member("ANTHROPIC_API_KEY_TEAM")
    child, pass_env = _claude_child(tmp_path, fake_bwrap, None, member=member)
    _assert_only_the_pass_list(child, pass_env)
    assert child["ANTHROPIC_API_KEY"] == "sk-ant-team"


def test_the_codex_author_keeps_its_key_and_nothing_foreign(parent_env, fake_bwrap, tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-own")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-other-vendor")
    child, pass_env = _codex_child(tmp_path, fake_bwrap, {"PATH": "/usr/bin", "HEADAS": "/opt/heasoft"})
    _assert_only_the_pass_list(child, pass_env)
    assert child["DEEPSEEK_API_KEY"] == "ds-own" and child["HEADAS"] == "/opt/heasoft"
    assert "CODEX_HOME" in child and "ANTHROPIC_API_KEY" not in child


def test_the_codex_author_gets_the_fallback_key_under_its_own_name(parent_env, fake_bwrap, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY_FALLBACK", "sk-oai-fallback")
    member = RoleModelConfig(name="o", provider="openai", model="gpt-5.6-terra", harness="openai-codex")
    child, pass_env = _codex_child(tmp_path, fake_bwrap, None, member=member)
    _assert_only_the_pass_list(child, pass_env)
    assert child["OPENAI_API_KEY"] == "sk-oai-fallback"
    assert "OPENAI_API_KEY_FALLBACK" not in child


@pytest.mark.slow
@pytest.mark.parametrize("harness", ["claude-agent-sdk", "openai-codex"])
def test_a_jailed_author_binary_sees_exactly_the_pass_list(parent_env, tmp_path, monkeypatch, harness):
    """Real ``bwrap``: each production launcher builder's script, started with this process's whole
    environment overlaid with the backend's own (as both SDKs start it), runs ``env`` in the jail."""
    import os
    import shutil
    import subprocess

    from auto_research.sandbox import jail
    from auto_research.sandbox.agent_env import agent_env_names

    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    env_binary = str(Path(shutil.which("env")).resolve())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-own")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-own")
    if harness == "claude-agent-sdk":
        from auto_research.sandbox.coder.claude_sdk import _build_options

        monkeypatch.setattr(jail, "harness_binary", lambda _h: env_binary)
        member = _claude_member()
        options = _build_options(worktree=tmp_path, member=member, system_prompt="p", escalation_server={},
                                 max_turns=1, worktree_base=tmp_path / "authoring", env={"HEADAS": "/opt/h"})
        script, overlay = options.cli_path, dict(options.env)
    else:
        from auto_research.sandbox.coder.codex_sdk import CodexBackend

        captured: dict = {}

        class _Client:
            def start(self): pass
            def initialize(self): pass
            def account_login_start(self, params): pass

        def factory(config, _approve):
            captured.update(script=config.codex_bin, env=dict(config.env or {}))
            return _Client()

        member = _codex_member()
        CodexBackend(member=member, worktree=tmp_path, system_prompt="p", env={"HEADAS": "/opt/h"},
                     codex_bin=env_binary, client_factory=factory)._build_client()
        script, overlay = captured["script"], captured["env"]
    spawn = {**os.environ, **overlay}
    done = subprocess.run([str(script), "-0"], env=spawn, capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr
    child = dict(e.decode().partition("=")[::2] for e in done.stdout.split(b"\0") if e)
    # bwrap itself sets HOME (the jail's home) and PWD (the directory it starts in).
    expected = {name for name in agent_env_names(member, overlay) if name in spawn} | {"HOME", "PWD"}
    assert set(child) == expected, (sorted(set(child) - expected), sorted(expected - set(child)))
    assert child["HEADAS"] == "/opt/h"


def test_the_jail_launcher_unsets_every_store_secret_whatever_env_it_is_spawned_with(secrets_held, tmp_path):
    """The Claude SDK's version check spawns the CLI with this process's whole environment (no
    ``options.env``): the launcher itself unsets each admin secret before the jailed binary runs."""
    import os
    import subprocess

    from auto_research.sandbox import jail
    from auto_research.sandbox.jail import JailPolicy, launcher

    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    binary = tmp_path / "bin" / "cli"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\nenv\n")
    binary.chmod(0o755)
    script = launcher(tmp_path / "cli-jailed", str(binary),
                      JailPolicy(ro=(), rw=(str(tmp_path),), network=False, home=None, label="secrets"), pass_env=None)
    done = subprocess.run([str(script), "-v"], env=dict(os.environ), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "PATH=" in done.stdout  # the binary ran and printed its environment
    assert not any(name in done.stdout or value in done.stdout for name, value in SECRETS.items())


@pytest.mark.slow
@pytest.mark.parametrize("harness", ["claude-agent-sdk", "openai-codex"])
def test_each_real_author_cli_still_starts_on_its_pass_list(parent_env, tmp_path, monkeypatch, harness):
    """Real ``bwrap`` and the real CLI: ``--version`` answers through the production launcher on the
    pass-list. (Measured 2026-11-22: both CLIs answer ``--version`` on an empty environment too, so
    this proves the jailed start only; that the SDKs' own variables, Claude's
    ``CLAUDE_CODE_ENTRYPOINT`` and ``CLAUDE_AGENT_SDK_VERSION``, reach the child is pinned by the
    spawn tests above. Codex's client sets nothing beyond ``env`` when given a ``codex_bin``.)"""
    import os
    import subprocess

    from auto_research.sandbox import jail

    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    if jail.harness_binary(harness) is None:
        pytest.skip(f"the {harness} CLI is not installed here")
    if harness == "claude-agent-sdk":
        from claude_agent_sdk import __version__

        from auto_research.sandbox.coder.claude_sdk import _build_options

        options = _build_options(worktree=tmp_path, member=_claude_member(), system_prompt="p",
                                 escalation_server={}, max_turns=1, worktree_base=tmp_path / "authoring")
        script = options.cli_path
        # The SDK's own merge (``subprocess_cli.connect``).
        spawn = {**os.environ, "CLAUDE_CODE_ENTRYPOINT": "sdk-py", **options.env,
                 "CLAUDE_AGENT_SDK_VERSION": __version__}
    else:
        from auto_research.sandbox.coder.codex_sdk import CodexBackend

        captured: dict = {}

        class _Client:
            def start(self): pass
            def initialize(self): pass
            def account_login_start(self, params): pass

        def factory(config, _approve):
            captured.update(script=config.codex_bin, env=dict(config.env or {}))
            return _Client()

        CodexBackend(member=_codex_member(), worktree=tmp_path, system_prompt="p",
                     client_factory=factory)._build_client()
        script, spawn = captured["script"], {**os.environ, **captured["env"]}
    done = subprocess.run([str(script), "--version"], env=spawn, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-800:]
    assert any(ch.isdigit() for ch in done.stdout), done.stdout


# ── row AUTH: the author's login (an official harness on its own vendor) ──────────────────────

LOGIN_VAR = "CLAUDE_CODE_OAUTH_TOKEN"


def _codex_login(monkeypatch, tmp_path) -> Path:
    """The user's Codex login under a runtime dir of this test's own (``tests/test_harness_login.py``)."""
    import json

    from auto_research.env import RUNTIME_DIR_ENV
    from tests.test_harness_login import codex_auth

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    path = tmp_path / "runtime" / "logins" / "openai-codex" / "auth.json"  # logins.codex_login_home()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(codex_auth()), encoding="utf-8")
    return path


class _LoginClient:
    """The Codex SDK client's surface ``CodexBackend`` drives at start, recording each login call."""

    def __init__(self) -> None:
        self.logins: list = []

    def start(self): pass

    def initialize(self): pass

    def account_login_start(self, params):
        self.logins.append(params)


def _codex_start(tmp_path, member) -> tuple[dict, _LoginClient]:
    from auto_research.sandbox.coder.codex_sdk import CodexBackend

    captured: dict = {}
    client = _LoginClient()

    def factory(config, _approve):
        captured.update(env=dict(config.env or {}), overrides=[str(o) for o in (config.config_overrides or ())])
        return client

    CodexBackend(member=member, worktree=tmp_path, system_prompt="p", codex_bin="/usr/bin/true",
                 client_factory=factory)._build_client()
    return captured, client


def test_the_claude_author_runs_on_the_login_with_no_key(parent_env, fake_bwrap, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-own")
    monkeypatch.setenv(LOGIN_VAR, "tok-login")
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")
    child, pass_env = _claude_child(tmp_path, fake_bwrap, None)
    _assert_only_the_pass_list(child, pass_env)
    assert child.get(LOGIN_VAR) == "tok-login" and "ANTHROPIC_API_KEY" not in child


def test_a_deepseek_author_on_codex_reads_and_passes_no_login(parent_env, fake_bwrap, tmp_path, monkeypatch):
    """Guard (user refinement 2026-12-05): a vendor without its own official harness keeps its key;
    neither the Claude login nor the Codex login file reaches its author."""
    _codex_login(monkeypatch, tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-own")
    monkeypatch.setenv(LOGIN_VAR, "tok-login")
    child, pass_env = _codex_child(tmp_path, fake_bwrap, None)
    _assert_only_the_pass_list(child, pass_env)
    assert child["DEEPSEEK_API_KEY"] == "ds-own" and LOGIN_VAR not in child
    assert not (Path(child["CODEX_HOME"]) / "auth.json").exists()


def test_an_openai_author_on_codex_starts_on_a_copy_of_the_login(parent_env, fake_bwrap, tmp_path, monkeypatch):
    login = _codex_login(monkeypatch, tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai-own")
    member = RoleModelConfig(name="o", provider="openai", model="gpt-5.6-terra", harness="openai-codex")
    captured, client = _codex_start(tmp_path, member)
    copy = Path(captured["env"]["CODEX_HOME"]) / "auth.json"
    assert copy.read_bytes() == login.read_bytes() and copy != login
    assert client.logins == []  # no API-key login on top of it
    assert "sk-oai-own" not in captured["env"].values()
    assert any("forced_login_method" in o and "chatgpt" in o for o in captured["overrides"])


def test_an_openai_author_without_a_login_logs_in_with_its_key(parent_env, fake_bwrap, tmp_path, monkeypatch):
    """Guard: no login file, today's API-key login."""
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai-own")
    member = RoleModelConfig(name="o", provider="openai", model="gpt-5.6-terra", harness="openai-codex")
    captured, client = _codex_start(tmp_path, member)
    assert len(client.logins) == 1 and not (Path(captured["env"]["CODEX_HOME"]) / "auth.json").exists()


def test_a_deepseek_coder_jail_mounts_no_claude_credential_file(fake_bwrap, tmp_path, monkeypatch):
    """Main's ruling R5: the operator's stored Claude login (``~/.claude/.credentials.json``) is bound
    into no coder jail; a DeepSeek-on-codex coder's launcher (the jail it starts in) names no such file."""
    home = tmp_path / "operator"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / ".credentials.json").write_text('{"claudeAiOauth": {}}')
    monkeypatch.setenv("HOME", str(home))
    from auto_research.sandbox.coder.codex_sdk import CodexBackend

    tree = tmp_path / "tree"
    tree.mkdir()
    launcher = CodexBackend(member=_codex_member(), worktree=tree, system_prompt="p")._jail_launcher(
        "/usr/bin/true", pass_env=("PATH",))
    text = Path(launcher).read_text(encoding="utf-8")
    assert "--setenv" in text and ".credentials.json" not in text and str(home / ".claude") not in text

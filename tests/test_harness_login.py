"""Row AUTH: an official agent harness authenticates with its vendor's login first, then the keys.

The login goes first only for a model on its own vendor's official harness (an Anthropic model on
``claude-agent-sdk``, an OpenAI model on ``openai-codex``: ``sandbox/coder/harness.py``'s
``HARNESS_ENDPOINTS`` value ``None``); every other pairing keeps keys only and reads no login (user,
2026-12-05). A refusal under the login (401/403: for the process; a usage limit: until its reset)
moves the process to the key and the turn goes on (main's rule 9), pinned here at the door: production's
``SessionDriver`` over the real ``ClaudeAgentRuntime`` and its real SDK client, the CLI's side faked
(:class:`tests.doubles.FakeClaudeCli`, refusing every request of a process started on the login).
Quick tier.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import time
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import pytest

from auto_research.models.types import RoleModelConfig
from tests.doubles import FakeClaudeCli as FakeCli
from tests.invariants.drivers import open_run

TOKEN = "tok-login-sentinel"
KEY = "sk-ant-key-sentinel"
LOGIN_VAR = "CLAUDE_CODE_OAUTH_TOKEN"

CLAUDE = RoleModelConfig(name="c", provider="anthropic", model="claude-sonnet-5", harness="claude-agent-sdk")
CODEX_OPENAI = RoleModelConfig(name="o", provider="openai", model="gpt-5.6-terra", harness="openai-codex")
CODEX_DEEPSEEK = RoleModelConfig(name="d", provider="deepseek", model="deepseek-flash", harness="openai-codex",
                                 base_url="https://api.deepseek.com/")
OWN_ANTHROPIC = RoleModelConfig(name="r", provider="anthropic", model="claude-fable-5")
OWN_OPENAI = RoleModelConfig(name="g", provider="openai", model="gpt-5.6-sol", harness="auto_research")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch):
    from auto_research.models import keys

    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    for name in (LOGIN_VAR, "ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY_FALLBACK", "OPENAI_API_KEY",
                 "OPENAI_API_KEY_FALLBACK", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    keys.reset_pools()
    yield
    keys.reset_pools()


def _runtime_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))


def _jwt(payload: dict) -> str:
    import base64

    def part(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none', 'typ': 'JWT'})}.{part(payload)}.sig"


def codex_auth(last_refresh: str | None = None) -> dict:
    """An ``auth.json`` as ``codex login`` writes it for a ChatGPT login (fake tokens)."""
    exp = int(time.time()) + 86400
    claims = {"email": "user@example.invalid", "exp": exp,
              "https://api.openai.com/auth": {"chatgpt_plan_type": "plus", "chatgpt_account_id": "acct-1",
                                              "chatgpt_user_id": "user-1"}}
    return {"OPENAI_API_KEY": None,
            "tokens": {"id_token": _jwt(claims), "access_token": _jwt({**claims, "aud": "codex"}),
                       "refresh_token": "rt-sentinel", "account_id": "acct-1"},
            "last_refresh": last_refresh or time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime())}


def write_codex_login(content: Any = None) -> Path:
    """The user's Codex login, where ``CODEX_HOME=<home> codex login --device-auth`` leaves it."""
    from auto_research.models.logins import codex_login_home

    home = codex_login_home()
    home.mkdir(parents=True, exist_ok=True)
    path = home / "auth.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content or codex_auth()), encoding="utf-8")
    return path


class _Watched(MutableMapping):
    """``os.environ`` recording every name read, so a test can say a variable was never read."""

    def __init__(self, real: Any) -> None:
        self._real, self.read = real, set()

    def __getitem__(self, key):
        self.read.add(key)
        return self._real[key]

    def get(self, key, default=None):
        self.read.add(key)
        return self._real.get(key, default)

    def __contains__(self, key):
        self.read.add(key)
        return key in self._real

    def __setitem__(self, key, value):
        self._real[key] = value

    def __delitem__(self, key):
        del self._real[key]

    def __iter__(self):
        return iter(self._real)

    def __len__(self):
        return len(self._real)

    def copy(self):
        return dict(self._real)


# ── which pairing takes a login ──────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="row AUTH: official_harness reads HARNESS_ENDPOINTS")
@pytest.mark.parametrize("member, official", [
    (CLAUDE, True), (CODEX_OPENAI, True), (CODEX_DEEPSEEK, False), (OWN_ANTHROPIC, False), (OWN_OPENAI, False),
    (RoleModelConfig(name="z", provider="zai", model="glm-5", harness="openai-codex",
                     base_url="https://api.z.ai/api/v1"), False),
])
def test_only_a_model_on_its_own_vendors_harness_takes_a_login(member, official):
    from auto_research.models.logins import official_harness

    assert official_harness(member) is official


# ── the order: login, primary, fallback ─────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="row AUTH: resolve_credential puts the login first")
def test_the_claude_login_goes_before_the_key(monkeypatch):
    from auto_research.models.logins import resolve_credential

    monkeypatch.setenv(LOGIN_VAR, TOKEN)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    credential = resolve_credential(CLAUDE)
    assert (credential.label, credential.billed) == ("login", "subscription")
    assert dict(credential.env) == {LOGIN_VAR: TOKEN}


@pytest.mark.xfail(strict=True, reason="row AUTH: resolve_credential falls to the keys")
def test_without_a_login_the_keys_go_in_their_order(monkeypatch):
    from auto_research.models.logins import resolve_credential

    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY_FALLBACK", KEY)
    credential = resolve_credential(CLAUDE)
    assert credential.label != "login" and credential.billed == "api"
    assert dict(credential.env) == {"ANTHROPIC_API_KEY": KEY}


@pytest.mark.xfail(strict=True, reason="row AUTH: a non-matching pairing reads and passes no login")
@pytest.mark.parametrize("member, key_var", [(OWN_ANTHROPIC, "ANTHROPIC_API_KEY"), (CODEX_DEEPSEEK, "DEEPSEEK_API_KEY"),
                                             (OWN_OPENAI, "OPENAI_API_KEY")])
def test_a_non_matching_pairing_reads_and_passes_no_login(monkeypatch, tmp_path, member, key_var):
    """User refinement 2026-12-05: keys only, the login never read, passed or copied."""
    import auto_research.models.logins as logins
    from auto_research.sandbox.agent_env import agent_env_names

    _runtime_dir(monkeypatch, tmp_path)
    write_codex_login()
    monkeypatch.setenv(LOGIN_VAR, TOKEN)
    monkeypatch.setenv(key_var, KEY)
    watched = _Watched(os.environ)
    monkeypatch.setattr(os, "environ", watched)
    credential = logins.resolve_credential(member)
    assert LOGIN_VAR not in watched.read
    assert credential.label == "primary" and credential.billed == "api" and credential.login_file is None
    assert TOKEN not in json.dumps(dict(credential.env)) and dict(credential.env) == {key_var: KEY}
    assert LOGIN_VAR not in agent_env_names(member, credential=credential)


@pytest.mark.xfail(strict=True, reason="row AUTH: a usage limit blocks the login until its reset")
def test_a_usage_limit_blocks_the_login_until_its_reset_and_a_401_for_the_process(monkeypatch):
    from auto_research.models import keys
    from auto_research.models.logins import login_blocked, refuse_login, resolve_credential

    monkeypatch.setenv(LOGIN_VAR, TOKEN)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    refuse_login("anthropic", reason="usage_limit", resets_at=time.time() + 3600)
    assert login_blocked("anthropic") and resolve_credential(CLAUDE).label == "primary"
    keys.reset_pools()
    refuse_login("anthropic", reason="usage_limit", resets_at=time.time() - 1)
    assert not login_blocked("anthropic") and resolve_credential(CLAUDE).label == "login"
    refuse_login("anthropic", reason="unauthorized")
    assert resolve_credential(CLAUDE).label == "primary"
    assert not login_blocked("openai")  # per provider
    keys.reset_pools()
    assert resolve_credential(CLAUDE).label == "login"


@pytest.mark.xfail(strict=True, reason="row AUTH: the Codex login is a file under the runtime dir")
def test_the_codex_login_is_its_auth_file_and_goes_before_the_key(monkeypatch, tmp_path):
    from auto_research.models.logins import codex_login_home, resolve_credential

    _runtime_dir(monkeypatch, tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai")
    assert resolve_credential(CODEX_OPENAI).label == "primary"
    path = write_codex_login()
    credential = resolve_credential(CODEX_OPENAI)
    assert codex_login_home() == tmp_path / "runtime" / "logins" / "openai-codex"
    assert (credential.label, credential.billed, credential.login_file) == ("login", "subscription", path)
    assert dict(credential.env) == {}


# ── the pass-list ───────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="row AUTH: the pass-list carries the credential in use")
def test_the_pass_list_carries_the_login_or_the_key_never_both(monkeypatch):
    from auto_research.models.logins import resolve_credential
    from auto_research.sandbox.agent_env import agent_env_names
    from auto_research.units.runtimes.claude_agent_sdk import KEY_VARIABLES

    monkeypatch.setenv(LOGIN_VAR, TOKEN)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    login = agent_env_names(CLAUDE, credential=resolve_credential(CLAUDE))
    assert LOGIN_VAR in login and "ANTHROPIC_API_KEY" not in login
    monkeypatch.delenv(LOGIN_VAR)
    key = agent_env_names(CLAUDE, credential=resolve_credential(CLAUDE))
    assert "ANTHROPIC_API_KEY" in key and LOGIN_VAR not in key
    assert LOGIN_VAR in KEY_VARIABLES  # the CLI's shell commands never see it


@pytest.mark.parametrize("on_login", [True, False])
def test_a_unit_cli_launched_on_the_login_starts_with_the_token_and_no_key(monkeypatch, tmp_path, on_login):
    """Main's grant (row AUTH): the launcher a unit's SDK process starts through
    (``units.runtimes.agent_launcher``, ``jail.launcher``) keeps the credential's pass-list, so with
    both the token and the key in this process the CLI holds the token and no key on the login, and
    the key and no token otherwise. ``bwrap`` is replaced by a script recording its environment (the
    kernel jail lies outside what this drives)."""
    import subprocess
    import sys
    from types import SimpleNamespace

    from auto_research.models.logins import resolve_credential
    from auto_research.sandbox import jail
    from auto_research.units.runtimes import agent_launcher

    out = tmp_path / "child.env"
    fake = tmp_path / "bin" / "bwrap"
    fake.parent.mkdir()
    fake.write_text(f"#!{sys.executable} -I\nimport os\n"
                    f"open({str(out)!r}, 'wb').write(b'\\0'.join(k + b'=' + v for k, v in os.environb.items()))\n")
    fake.chmod(0o755)
    monkeypatch.setattr(jail, "bwrap_path", lambda: str(fake))
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    if on_login:
        monkeypatch.setenv(LOGIN_VAR, TOKEN)
    credential = resolve_credential(CLAUDE)
    assert credential.login is on_login
    unit = SimpleNamespace(definition=SimpleNamespace(execution=False))
    policy = jail.JailPolicy(home=str(tmp_path / "home"), tmp=str(tmp_path / "tmp"), label="login-test")
    launcher, env = agent_launcher(unit, CLAUDE, sys.executable, policy, tmp_path, dict(credential.env),
                                   name="cli", credential=credential)
    # The SDK starts its CLI from this process's whole environment overlaid with ``env``.
    subprocess.run([str(launcher)], env={**os.environ, LOGIN_VAR: TOKEN, **env}, check=True, timeout=60)
    child = dict(e.decode().partition("=")[::2] for e in out.read_bytes().split(b"\0") if e)
    if on_login:
        assert child.get(LOGIN_VAR) == TOKEN and "ANTHROPIC_API_KEY" not in child
    else:
        assert child.get("ANTHROPIC_API_KEY") == KEY and LOGIN_VAR not in child


# ── the Claude unit runtime at the door ─────────────────────────────────────────────────────


def _on_claude_sdk(run: Any, **options: Any) -> list[FakeCli]:
    """The worker seat on its Anthropic member run by claude-agent-sdk (``harness:`` as ``models.yaml``
    names it), on production's ``SessionDriver`` over the real runtime; each session's CLI a fake."""
    from auto_research.units.runtime import SessionDriver
    from auto_research.units.runtimes.claude_agent_sdk import ClaudeAgentRuntime

    unit = run.seats["worker"]
    member = unit.model.config.model_copy(update={"provider": "anthropic", "model": "claude-sonnet-5",
                                                  "harness": "claude-agent-sdk", "key_env": None})
    unit.model = dataclasses.replace(unit.model, config=member)
    clis: list[FakeCli] = []

    def factory(seat: Any) -> ClaudeAgentRuntime:
        cli = FakeCli(seat, **options)

        def transport(sdk_options: Any) -> FakeCli:
            cli.options = sdk_options
            return cli

        runtime = ClaudeAgentRuntime(seat, transport=transport)
        cli.runtime = runtime
        clis.append(cli)
        return runtime

    unit.driver = SessionDriver(unit, factory)
    return clis


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, 60))


def _ledger(run: Any, name: str) -> list[dict]:
    return [e["data"] for e in run.ledger_events() if e["event"].endswith(name)]


async def _claude_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str], *,
                       filing: bool = True, **options: Any) -> tuple[Any, list[FakeCli], dict[str, list[dict]]]:
    """One worker turn on claude-agent-sdk with ``env`` as the Anthropic credentials, set once the run
    is open: the run replaces the provider keys with stand-ins of its own (W4). Each name is first set
    here, so the process's own value is what the test's teardown puts back. ``filing``: the worker's
    filing script (else none: a turn whose model is never called)."""
    from auto_research.models import keys

    names = (LOGIN_VAR, "ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY_FALLBACK")
    for name in names:
        monkeypatch.setenv(name, "")
    async with open_run(tmp_path) as run:
        for name in names:
            if name in env:
                monkeypatch.setenv(name, env[name])
            else:
                monkeypatch.delenv(name, raising=False)
        keys.reset_pools()
        clis = _on_claude_sdk(run, **options)
        turn = await run.turn("worker", run.file_script("worker") if filing else [])
        lines = {name: _ledger(run, name) for name in ("session.open", "auth.failover", "cost.call")}
        return turn, clis, lines


@pytest.mark.xfail(strict=True, reason="row AUTH: a Claude session starts on the login, recorded by name")
def test_a_claude_session_runs_on_the_login_and_records_it(monkeypatch, tmp_path):
    turn, clis, lines = _run(_claude_turn(tmp_path, monkeypatch, {LOGIN_VAR: TOKEN, "ANTHROPIC_API_KEY": KEY}))
    assert turn.filed, turn.error
    env = clis[0].envs[0]
    assert env.get(LOGIN_VAR) == TOKEN and "ANTHROPIC_API_KEY" not in env
    assert [(d.get("credential"), d.get("billed")) for d in lines["session.open"]][:1] == [("login", "subscription")]
    # The CLI's own cost (its results' figure); the fake answers each request through the unit's
    # model handle, whose adapter books calls of its own, which no real CLI makes.
    cli_costs = [d for d in lines["cost.call"] if d.get("price_source") == "claude_sdk"]
    assert cli_costs and {d.get("billed") for d in cli_costs} == {"subscription"}
    assert TOKEN not in json.dumps(lines)  # names only on the ledger
    assert not lines["auth.failover"]


@pytest.mark.xfail(strict=True, reason="row AUTH: a refused login fails over to the key and the turn goes on")
@pytest.mark.parametrize("refusal, reason", [("rate_limit", "usage_limit"), ("authentication_failed", "unauthorized")])
def test_a_login_the_subscription_refuses_fails_over_to_the_key_and_the_turn_files(monkeypatch, tmp_path,
                                                                                  refusal, reason):

    turn, clis, lines = _run(_claude_turn(tmp_path, monkeypatch, {LOGIN_VAR: TOKEN, "ANTHROPIC_API_KEY": KEY},
                                          refuse_login=refusal))
    assert turn.filed and turn.error is None, turn.error
    (failover,) = lines["auth.failover"]
    assert (failover["from"], failover["to"], failover["reason"]) == ("login", "primary", reason)
    assert failover["provider"] == "anthropic" and failover["runtime"] == "claude-agent-sdk"
    assert (failover.get("resets_at") is not None) == (reason == "usage_limit")
    envs = [env for cli in clis for env in cli.envs]
    assert envs[0].get(LOGIN_VAR) == TOKEN and "ANTHROPIC_API_KEY" not in envs[0]
    assert envs[-1].get("ANTHROPIC_API_KEY") == KEY and LOGIN_VAR not in envs[-1]
    from auto_research.harness.driven import FAILOVER_NOTICE
    assert any(entry[0] == "echo" and FAILOVER_NOTICE in entry[1] for cli in clis for entry in cli.log)
    credentials = [d.get("credential") for d in lines["session.open"]]
    assert credentials[0] == "login" and credentials[-1] == "primary"
    assert any(d.get("reason") == "failover" for d in lines["session.open"])
    cli_costs = [d for d in lines["cost.call"] if d.get("price_source") == "claude_sdk"]
    assert {d.get("billed") for d in cli_costs} == {"subscription", "api"}  # each process by its credential
    assert TOKEN not in json.dumps(lines) and KEY not in json.dumps(lines)


@pytest.mark.xfail(strict=True, reason="row AUTH: a refused login with no key left is today's account-wide failure")
def test_a_refused_login_with_no_key_left_ends_the_turn_account_wide(monkeypatch, tmp_path):
    from auto_research.harness.loop import ModelCallFailed

    turn, clis, lines = _run(_claude_turn(tmp_path, monkeypatch, {LOGIN_VAR: TOKEN}, filing=False,
                                          refuse_login="authentication_failed"))
    assert ("refused", "authentication_failed") in clis[0].log  # it ran on the login
    assert isinstance(turn.error, ModelCallFailed) and turn.error.account_wide, turn.error
    assert not lines["auth.failover"]


# ── the Codex login: copies, write-back, configuration ──────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="row AUTH: a Codex session starts on a copy of the login and writes back a refresh")
def test_a_codex_home_gets_a_copy_and_only_a_newer_refresh_is_written_back(monkeypatch, tmp_path):
    from auto_research.models.logins import seed_codex_home, write_back_codex_login

    _runtime_dir(monkeypatch, tmp_path)
    login = write_codex_login(codex_auth("2026-12-01T00:00:00.000000Z"))
    original = login.read_bytes()
    home = tmp_path / "session-home"
    home.mkdir()
    seed_codex_home(home)
    copy = home / "auth.json"
    assert copy.read_bytes() == original and (copy.stat().st_mode & 0o777) == 0o600
    assert write_back_codex_login(home) is False and login.read_bytes() == original
    refreshed = codex_auth("2026-12-05T00:00:00.000000Z")
    copy.write_text(json.dumps(refreshed), encoding="utf-8")
    assert write_back_codex_login(home) is True
    assert json.loads(login.read_text(encoding="utf-8")) == refreshed
    stale = codex_auth("2026-11-01T00:00:00.000000Z")
    copy.write_text(json.dumps(stale), encoding="utf-8")
    assert write_back_codex_login(home) is False
    assert json.loads(login.read_text(encoding="utf-8")) == refreshed


@pytest.mark.xfail(strict=True, reason="row AUTH: codex_login_stale reads last_refresh")
def test_a_codex_login_is_stale_past_its_days(tmp_path):
    from auto_research.models.logins import codex_login_stale

    path = tmp_path / "auth.json"
    path.write_text(json.dumps(codex_auth("2020-01-01T00:00:00.000000Z")), encoding="utf-8")
    assert codex_login_stale(path, 4)
    path.write_text(json.dumps(codex_auth()), encoding="utf-8")
    assert not codex_login_stale(path, 4)


@pytest.mark.xfail(strict=True, reason="row AUTH: a Codex session on the login keeps it in a file, ChatGPT only")
def test_a_codex_session_on_the_login_is_configured_for_chatgpt_and_on_a_key_as_today(monkeypatch, tmp_path):
    from auto_research.models.logins import resolve_credential
    from auto_research.units.runtimes.openai_codex import _config

    _runtime_dir(monkeypatch, tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai")
    key = _config(CODEX_OPENAI, url="http://127.0.0.1:1/mcp", token_env="T", timeout_s=1, web=False,
                  credential=resolve_credential(CODEX_OPENAI))
    assert (key["cli_auth_credentials_store"], key["forced_login_method"]) == ("ephemeral", "api")
    write_codex_login()
    login = _config(CODEX_OPENAI, url="http://127.0.0.1:1/mcp", token_env="T", timeout_s=1, web=False,
                    credential=resolve_credential(CODEX_OPENAI))
    assert (login["cli_auth_credentials_store"], login["forced_login_method"]) == ("file", "chatgpt")


# ── the launch ──────────────────────────────────────────────────────────────────────────────


def _config_with_matched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *overrides: Any) -> Path:
    """The repository's configuration with the ``coder`` role on ``overrides`` (``SeatOverride``s), so
    the configuration holds a member on its own vendor's official harness."""
    from auto_research.config_paths import CONFIG_DIR_ENV
    from tests.seats import write_config_dir

    path = write_config_dir(tmp_path / "config", {"coder": list(overrides)})
    monkeypatch.setenv(CONFIG_DIR_ENV, str(path))
    return path


def _harness_logins() -> None:
    import inspect

    from auto_research.models.logins import check_harness_logins

    result = check_harness_logins()
    if inspect.isawaitable(result):
        asyncio.run(result)


@pytest.mark.xfail(strict=True, reason="row AUTH: preflight harness_logins")
def test_the_login_check_is_registered_after_the_key_fallbacks():
    from auto_research.preflight import build_default_preflight

    names = build_default_preflight().names()
    assert names.index("harness_logins") == names.index("api_key_fallbacks") + 1


@pytest.mark.xfail(strict=True, reason="row AUTH: preflight harness_logins refuses a blank login or none at all")
def test_the_launch_refuses_a_blank_login_and_a_member_with_neither_login_nor_key(monkeypatch, tmp_path):
    from tests.seats import SeatOverride

    _config_with_matched(tmp_path, monkeypatch, SeatOverride("anthropic", "claude-sonnet-5", harness="claude-agent-sdk"))
    monkeypatch.setenv(LOGIN_VAR, "   ")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    with pytest.raises(Exception, match=LOGIN_VAR):
        _harness_logins()
    monkeypatch.delenv(LOGIN_VAR)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(Exception, match="ANTHROPIC_API_KEY"):
        _harness_logins()
    monkeypatch.setenv(LOGIN_VAR, TOKEN)
    _harness_logins()  # the login alone is enough


@pytest.mark.xfail(strict=True, reason="row AUTH: preflight harness_logins refuses an unreadable Codex login")
@pytest.mark.parametrize("content", ["not json", json.dumps({"OPENAI_API_KEY": None})])
def test_the_launch_refuses_a_codex_login_it_cannot_read(monkeypatch, tmp_path, content):
    from tests.seats import SeatOverride

    _runtime_dir(monkeypatch, tmp_path)
    _config_with_matched(tmp_path, monkeypatch, SeatOverride("openai", "gpt-5.6-terra", harness="openai-codex"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai")
    write_codex_login(content)
    with pytest.raises(Exception, match="auth.json"):
        _harness_logins()


@pytest.mark.xfail(strict=True, reason="row AUTH: the required keys accept a login for its own vendor's harness")
def test_a_member_on_its_own_vendors_harness_is_satisfied_by_its_login(monkeypatch, tmp_path):
    from auto_research import env
    from tests.seats import SeatOverride, write_config_dir
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.models.registry import load_registry

    import yaml

    source = yaml.safe_load((Path(__file__).resolve().parents[1] / "config" / "models.yaml").read_text())
    matched = SeatOverride("anthropic", "claude-sonnet-5", harness="claude-agent-sdk")
    overrides = {role: [matched] for role, group in source["roles"].items()
                 if any(m.get("provider") == "anthropic" for m in group["members"])}
    monkeypatch.setenv(CONFIG_DIR_ENV, str(write_config_dir(tmp_path / "config", overrides)))
    assert all(m.harness == "claude-agent-sdk" for g in load_registry().config.roles.values()
               for m in g.members if m.provider == "anthropic")
    dotenv = tmp_path / ".env"
    dotenv.write_text("", encoding="utf-8")
    monkeypatch.setattr(env, "_ENV_FILE", dotenv)
    groups, _ = env._model_key_groups()
    for group in (*env._REQUIRED, *groups):
        if "ANTHROPIC_API_KEY" not in group and LOGIN_VAR not in group:
            monkeypatch.setenv(group[0], "x")
    monkeypatch.setenv(LOGIN_VAR, TOKEN)
    env.check_required_env()
    monkeypatch.delenv(LOGIN_VAR)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        env.check_required_env()


@pytest.mark.xfail(strict=True, reason="row AUTH: .env.example names the Claude login variable")
def test_the_env_template_names_the_claude_login():
    text = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    assert LOGIN_VAR in text and "codex login --device-auth" in text

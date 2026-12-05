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


@pytest.mark.parametrize("member, official", [
    (CLAUDE, True), (CODEX_OPENAI, True), (CODEX_DEEPSEEK, False), (OWN_ANTHROPIC, False), (OWN_OPENAI, False),
    (RoleModelConfig(name="z", provider="zai", model="glm-5", harness="openai-codex",
                     base_url="https://api.z.ai/api/v1"), False),
])
def test_only_a_model_on_its_own_vendors_harness_takes_a_login(member, official):
    from auto_research.models.logins import official_harness

    assert official_harness(member) is official


# ── the order: login, primary, fallback ─────────────────────────────────────────────────────


def test_the_claude_login_goes_before_the_key(monkeypatch):
    from auto_research.models.logins import resolve_credential

    monkeypatch.setenv(LOGIN_VAR, TOKEN)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    credential = resolve_credential(CLAUDE)
    assert (credential.label, credential.billed) == ("login", "subscription")
    assert dict(credential.env) == {LOGIN_VAR: TOKEN}


def test_without_a_login_the_keys_go_in_their_order(monkeypatch):
    from auto_research.models.logins import resolve_credential

    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY_FALLBACK", KEY)
    credential = resolve_credential(CLAUDE)
    assert credential.label != "login" and credential.billed == "api"
    assert dict(credential.env) == {"ANTHROPIC_API_KEY": KEY}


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
                       filing: bool = True, work: bool = False,
                       **options: Any) -> tuple[Any, list[FakeCli], dict[str, list[dict]]]:
    """One worker turn on claude-agent-sdk with ``env`` as the Anthropic credentials, set once the run
    is open: the run replaces the provider keys with stand-ins of its own (W4). Each name is first set
    here, so the process's own value is what the test's teardown puts back. ``filing``: the worker's
    filing script (else none: a turn whose model is never called); ``work``: a toolkit call first (a
    door call minting a receipt), so a refusal at the second request lands mid-turn. The lines hold
    the whole ledger under ``"all"`` and the run's ``receipts`` of the worker's results."""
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
        script = [*(run.evidence_steps("worker") if work else []), *(run.file_script("worker") if filing else [])]
        turn = await run.turn("worker", script)
        lines: dict[str, Any] = {name: _ledger(run, name) for name in ("session.open", "auth.failover", "cost.call",
                                                                       "tool_call", "session.reseed")}
        lines["all"] = run.ledger_events()
        lines["receipts"] = run.receipts.receipts(source=run.source("worker"), kind="result")
        return turn, clis, lines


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
    assert TOKEN not in json.dumps(lines["all"], default=str)  # names only, anywhere on the ledger
    assert not lines["auth.failover"]


@pytest.mark.parametrize("refusal, reason", [("rate_limit", "usage_limit"), ("authentication_failed", "unauthorized")])
def test_a_login_the_subscription_refuses_fails_over_to_the_key_and_the_turn_files(monkeypatch, tmp_path,
                                                                                  refusal, reason):
    """Refused mid-turn (review #5): the second request of the login process, after its first
    request's toolkit call ran; that call runs once, mints one receipt, and the turn files."""
    turn, clis, lines = _run(_claude_turn(tmp_path, monkeypatch, {LOGIN_VAR: TOKEN, "ANTHROPIC_API_KEY": KEY},
                                          work=True, refuse_login=refusal, refuse_at=2))
    assert turn.filed and turn.error is None, turn.error
    assert ("refused", refusal) in clis[0].log
    assert [d["tool"] for d in lines["tool_call"]].count("research_toolkit_demo_utils_band_pa_summary") == 1
    assert len(lines["receipts"]) == 1
    (failover,) = lines["auth.failover"]
    assert (failover["from"], failover["to"], failover["reason"]) == ("login", "primary", reason)
    assert failover["outcome"] == "resumed"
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
    ledger = json.dumps(lines["all"], default=str)
    assert TOKEN not in ledger and KEY not in ledger


def test_a_session_the_cli_cannot_reopen_on_the_key_restarts_from_the_ledger_and_files(monkeypatch, tmp_path):
    """Review #6: the reopen on the key fails (``SessionNotResumable``): the session restarts on the
    key from the shadow transcript (R2e's reseed), recorded with its outcome, and the turn files."""
    turn, clis, lines = _run(_claude_turn(tmp_path, monkeypatch, {LOGIN_VAR: TOKEN, "ANTHROPIC_API_KEY": KEY},
                                          work=True, refuse_login="rate_limit", refuse_at=2, refuse_resume=True))
    assert turn.filed and turn.error is None, turn.error
    (failover,) = lines["auth.failover"]
    assert (failover["to"], failover["outcome"]) == ("primary", "reseeded") and failover.get("error")
    reopened = [d for d in lines["session.open"] if d.get("reason") == "failover"]
    assert reopened and reopened[-1]["credential"] == "primary"
    assert [d["tool"] for d in lines["tool_call"]].count("research_toolkit_demo_utils_band_pa_summary") == 1


@pytest.mark.parametrize("refusal, status", [("authentication_failed", "api"), ("rate_limit", "api"),
                                             ("authentication_failed", None)])
def test_a_refused_login_with_no_key_left_ends_the_turn_account_wide(monkeypatch, tmp_path, refusal, status):
    """Main's ruling R6: a refusal no key relieves is account-wide whatever its reason or status (a
    401, a 429 usage limit, an ``authentication_failed`` the API gave no status for)."""
    from auto_research.harness.loop import ModelCallFailed

    turn, clis, lines = _run(_claude_turn(tmp_path, monkeypatch, {LOGIN_VAR: TOKEN}, filing=False,
                                          refuse_login=refusal, refuse_status=status))
    assert ("refused", refusal) in clis[0].log  # it ran on the login
    assert isinstance(turn.error, ModelCallFailed) and turn.error.account_wide, turn.error
    assert not lines["auth.failover"]


# ── the Codex login: copies, write-back, configuration ──────────────────────────────────────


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


def test_a_codex_login_is_stale_past_its_days(tmp_path):
    from auto_research.models.logins import codex_login_stale

    path = tmp_path / "auth.json"
    path.write_text(json.dumps(codex_auth("2020-01-01T00:00:00.000000Z")), encoding="utf-8")
    assert codex_login_stale(path, 4)
    path.write_text(json.dumps(codex_auth()), encoding="utf-8")
    assert not codex_login_stale(path, 4)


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


def test_the_login_check_is_registered_after_the_key_fallbacks():
    from auto_research.preflight import build_default_preflight

    names = build_default_preflight().names()
    assert names.index("harness_logins") == names.index("api_key_fallbacks") + 1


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


@pytest.mark.parametrize("content", ["not json", json.dumps({"OPENAI_API_KEY": None})])
def test_the_launch_refuses_a_codex_login_it_cannot_read(monkeypatch, tmp_path, content):
    from tests.seats import SeatOverride

    _runtime_dir(monkeypatch, tmp_path)
    _config_with_matched(tmp_path, monkeypatch, SeatOverride("openai", "gpt-5.6-terra", harness="openai-codex"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai")
    write_codex_login(content)
    with pytest.raises(Exception, match="auth.json"):
        _harness_logins()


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


def test_the_env_template_names_the_claude_login():
    text = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    assert LOGIN_VAR in text and "codex login --device-auth" in text


# ── review fixes (main's rulings R6-R9 and the mechanical findings, 2026-12-05) ─────────────


def test_a_login_refused_while_the_turn_stops_for_a_compaction_fails_over_and_the_turn_files(tmp_path,
                                                                                           monkeypatch):
    """Review #2: a refused login that ends the runtime's turn while it stops for our compaction
    (``DrivenTurn._to_stop``) moves the session to the key, recorded without the notice (the
    compaction's record opens the next SDK turn), and the turn compacts and files."""
    from auto_research.harness.runtime import Failed, LoginRefused, Stopped
    from auto_research.models.types import ModelResponse, ModelUsage, ToolCall
    from auto_research.units.runtime import SessionDriver
    from tests.doubles import ScriptedRuntime
    from tests.runtimes import scripted
    from tests.test_session_compaction import _compaction, _lines, _sections, _window

    class Refusing(ScriptedRuntime):
        """Its turn, stopped for the compaction, ends refused on the login instead; its
        ``fail_over`` (the driver's side under test) moves it to the key."""

        failed_over: list = []

        def _emit(self, event):
            if isinstance(event, Stopped) and event.interrupted and not self.failed_over:
                event = Failed(LoginRefused("refused on the login", provider="anthropic",
                                            reason="usage_limit", status=429, resets_at=123.0),
                               provider="anthropic")
            super()._emit(event)

        async def fail_over(self, cause):
            self.failed_over.append(cause.reason)
            return "primary"

    _compaction(monkeypatch)

    async def go():
        async with open_run(tmp_path) as run:
            unit = run.seats["worker"]
            unit.driver = SessionDriver(unit, scripted(Refusing))
            _window(unit)
            first = ModelResponse(stop="tool_use", tool_calls=[
                ToolCall(id="c1", name="list_peers", arguments={})], usage=ModelUsage(input_tokens=90_000))
            fork = ModelResponse(stop="end_turn", parsed=_sections())
            return await run.turn("worker", [first, fork, *run.file_script("worker")])

    turn = asyncio.run(go())
    assert turn.filed and turn.error is None, turn.error
    (failover,) = _lines(turn, "auth.failover")
    assert (failover["to"], failover["outcome"], failover["reason"]) == ("primary", "resumed", "usage_limit")
    assert "message" not in failover  # no notice: the record opens the next SDK turn
    assert Refusing.failed_over == ["usage_limit"]
    assert _lines(turn, "compaction")


def test_a_claude_resume_books_a_dead_login_process_as_billed_to_the_subscription(tmp_path):
    """Review #4: the requests a dead CLI process on the login streamed are booked at the resume as
    its ``session.open`` recorded them (``billed: subscription``), not by the resuming process."""
    from types import SimpleNamespace

    from auto_research.observability.costs import install_cost_meter
    from auto_research.units.runtimes.claude_agent_sdk import ClaudeAgentRuntime
    from tests.test_unit_session_resume import _assistant

    member = RoleModelConfig(name="m", provider="anthropic", model="claude-sonnet-5")
    transcript = tmp_path / "s.jsonl"
    transcript.write_text("\n".join([json.dumps({"type": "user", "message": {"role": "user", "content": "t"}}),
                                     _assistant("m1", 10)]))
    booked: list = []

    async def go():
        meter = install_cost_meter(run_id="auth-resume-book")

        async def record(*args, **kwargs):
            booked.append(kwargs.get("billed"))

        meter.record_call = record
        runtime = ClaudeAgentRuntime(SimpleNamespace(role="worker", definition=None, agent_key="w",
                                                     model=SimpleNamespace(config=member)))
        runtime._booking_billed = "subscription"  # what ``resume`` sets from the recorded line
        await runtime._book_transcript(transcript, None)

    asyncio.run(go())
    assert booked == ["subscription"]


def _metrics_ledger(path: Path) -> None:
    """Priced calls on a ledger, through production's meter: one on a key, one billed to the
    subscription, and a CLI's session total billed to it."""
    from auto_research.monitor import RunMonitor
    from auto_research.observability.costs import CostMeter
    from tests.test_run_metrics import PRICED, _price_map

    async def go():
        meter = CostMeter(monitor=RunMonitor(chatter=10, jsonl_path=path))
        meter.prices = _price_map()
        from auto_research.models.types import ModelUsage

        await meter.record_call("analyst", PRICED, ModelUsage(input_tokens=3))  # $3, api
        await meter.record_call("analyst", PRICED, ModelUsage(input_tokens=5), billed="subscription")  # $5
        await meter.record_session_total(role="analyst", member="m", provider="anthropic", model="x",
                                         session_id="s", cumulative_usd=2.0, billed="subscription")  # $2

    asyncio.run(go())


def test_the_run_metrics_say_what_a_subscription_was_billed(tmp_path):
    """Main's ruling R9: ``run.metrics`` (and so ``result.json``) holds ``subscription_usd`` beside
    the total, and ``/status`` reads one line "of which billed to a subscription"."""
    from auto_research.hitl.commands import CommandContext, dispatch_command
    from auto_research.monitor.metrics import ledger_metrics
    from auto_research.run_control import RunControl

    ledger = tmp_path / "monitor.jsonl"
    _metrics_ledger(ledger)
    metrics = ledger_metrics(ledger)
    assert metrics["cost_usd"] == 10 and metrics["subscription_usd"] == 7

    async def answer(question: str) -> str:
        return "ok"

    reply = asyncio.run(dispatch_command("/status", CommandContext(
        run_control=RunControl(), roster=lambda: [], monitor_jsonl_path=ledger, status_answer=answer)))
    assert "$10.0000 over 3 call(s), of which billed to a subscription $7.0000" in reply


def test_a_codex_copy_is_written_back_and_removed_at_close_and_a_leftover_one_before_reuse(monkeypatch, tmp_path):
    """Review #8, #9: a session's copy is written back when refreshed and then removed, so no refresh
    token stays in the run folder; a copy a dead process left is written back before the home is
    pruned or seeded again."""
    from auto_research.models.logins import retire_codex_copy, seed_codex_home

    _runtime_dir(monkeypatch, tmp_path)
    login = write_codex_login(codex_auth("2026-12-01T00:00:00.000000Z"))
    home = tmp_path / "session"
    copy = seed_codex_home(home)
    assert retire_codex_copy(home) is False and not copy.exists()
    seed_codex_home(home)
    refreshed = codex_auth("2026-12-05T00:00:00.000000Z")
    copy.write_text(json.dumps(refreshed), encoding="utf-8")
    assert retire_codex_copy(home) is True and not copy.exists()
    assert json.loads(login.read_text(encoding="utf-8")) == refreshed


def test_a_credential_never_prints_its_token(monkeypatch):
    """Review #17: a credential's repr names the label, never the value."""
    from auto_research.models.logins import resolve_credential

    monkeypatch.setenv(LOGIN_VAR, TOKEN)
    assert TOKEN not in repr(resolve_credential(CLAUDE))


# ── the coder: a refused login blocks it, so the next session resolves the key (main's ruling R8) ──


class _CoderClient:
    """The Claude coder's SDK client as ``_drive_author`` drives it: one turn the subscription
    refused, as the CLI reports it (a rejecting rate-limit event, the error on the assistant message,
    an error result with the API's status)."""

    def __init__(self, status: int | None) -> None:
        self.status = status

    async def query(self, message):
        pass

    async def receive_response(self):
        from claude_agent_sdk import AssistantMessage, RateLimitEvent, ResultMessage, TextBlock
        from claude_agent_sdk.types import RateLimitInfo

        yield RateLimitEvent(rate_limit_info=RateLimitInfo(status="rejected", resets_at=int(time.time()) + 600),
                             uuid="u1", session_id="s")
        yield AssistantMessage(content=[TextBlock(text="You've hit your limit")], model="m", error="rate_limit")
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=True, num_turns=1,
                            session_id="s", api_error_status=self.status)


@pytest.mark.parametrize("status", [429, None])
def test_a_claude_coder_refused_on_the_login_leaves_the_next_session_the_key(monkeypatch, status):
    from auto_research.models.logins import login_blocked, resolve_credential
    from auto_research.sandbox.coder.claude_sdk import _drive_author

    monkeypatch.setenv(LOGIN_VAR, TOKEN)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    assert resolve_credential(CLAUDE).label == "login"
    asyncio.run(_drive_author(_CoderClient(status), "brief", billed="subscription"))
    assert login_blocked("anthropic") and resolve_credential(CLAUDE).label == "primary"


def test_a_claude_coder_on_a_key_never_blocks_the_login(monkeypatch):
    from auto_research.models.logins import login_blocked
    from auto_research.sandbox.coder.claude_sdk import _drive_author

    asyncio.run(_drive_author(_CoderClient(429), "brief", billed="api"))
    assert not login_blocked("anthropic")


def test_a_codex_coder_refused_on_the_login_leaves_the_next_session_the_key(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from openai_codex.generated.v2_all import CodexErrorInfo, TurnError

    from auto_research.models.logins import login_blocked, resolve_credential
    from auto_research.sandbox.coder.codex_sdk import CodexBackend

    _runtime_dir(monkeypatch, tmp_path)
    write_codex_login()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai")
    backend = CodexBackend(member=CODEX_OPENAI, worktree=tmp_path, system_prompt="p")
    assert backend.credential.login
    error = TurnError(message="You've hit your usage limit.", codex_error_info=CodexErrorInfo("usageLimitExceeded"))
    note = SimpleNamespace(method="turn/completed", payload=SimpleNamespace(
        turn=SimpleNamespace(status="failed", error=error)))
    asyncio.run(backend._record_notification(note, []))
    assert login_blocked("openai") and resolve_credential(CODEX_OPENAI).label == "primary"


# ── the launch refresh of a stale Codex login (main's ruling R7) ─────────────────────────────


#: A stand-in for the Codex app-server (``$CODEX_BIN``, which ``resolve_codex_bin`` reads): the JSON-RPC
#: it is asked at the launch refresh, ``initialize`` then ``account/read {refreshToken: true}``. A login
#: whose refresh token is ``rt-revoked`` is refused as Codex refuses one; any other is refreshed in place
#: (a new ``last_refresh``). Host python, which every jail mounts (``/usr``).
_FAKE_APP_SERVER = r"""#!/usr/bin/python3 -I
import datetime, json, os, sys
home = os.environ["CODEX_HOME"]
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    if msg.get("method") == "initialize":
        out = {"id": msg["id"], "result": {"userAgent": "codex_cli_rs/0.171.0"}}
    elif msg.get("method") == "account/read":
        path = os.path.join(home, "auth.json")
        auth = json.load(open(path))
        if auth["tokens"]["refresh_token"] == "rt-revoked":
            out = {"id": msg["id"], "error": {"code": -32603,
                   "message": "Your access token could not be refreshed. Please log out and sign in again."}}
        else:
            auth["last_refresh"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            json.dump(auth, open(path, "w"))
            out = {"id": msg["id"], "result": {"requiresOpenaiAuth": True}}
    else:
        out = {"id": msg["id"], "result": {}}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
"""


@pytest.mark.slow
@pytest.mark.parametrize("revoked, key, outcome", [(False, True, "refreshed"), (True, True, "warning"),
                                                    (True, False, "refused")])
def test_a_stale_codex_login_is_refreshed_at_launch_and_a_failed_refresh_warns_only_beside_a_key(
        monkeypatch, tmp_path, revoked, key, outcome):
    """Main's ruling R7: a login staler than ``codex_login_refresh_days`` is refreshed once, in one
    jailed app-server; a refresh that fails is a ``PreflightWarning`` when every matched OpenAI member
    has a key, a refusal when the login is its only credential."""
    from auto_research.models.logins import codex_login_stale
    from auto_research.preflight import PreflightWarning
    from tests.seats import SeatOverride

    _runtime_dir(monkeypatch, tmp_path)
    _config_with_matched(tmp_path, monkeypatch, SeatOverride("openai", "gpt-5.6-terra", harness="openai-codex"))
    if key:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-oai")
    stale = codex_auth("2020-01-01T00:00:00.000000Z")
    if revoked:
        stale["tokens"]["refresh_token"] = "rt-revoked"
    login = write_codex_login(stale)
    fake = tmp_path / "bin" / "codex"
    fake.parent.mkdir()
    fake.write_text(_FAKE_APP_SERVER, encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("CODEX_BIN", str(fake))
    if outcome == "refreshed":
        _harness_logins()
        assert not codex_login_stale(login, 4)
    elif outcome == "warning":
        with pytest.raises(PreflightWarning, match="Please log out and sign in again"):
            _harness_logins()
    else:
        with pytest.raises(RuntimeError, match="sign in again.*only credential") as raised:
            _harness_logins()
        assert not isinstance(raised.value, PreflightWarning)

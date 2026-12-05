"""The vendor login an official agent harness signs in with before the API keys (row AUTH).

An official agent harness authenticates in this order: its vendor's login (the user's subscription),
then the primary API key, then the fallback key (user rulings 2026-12-05). Only a model on its own
vendor's harness takes a login: an Anthropic model on ``claude-agent-sdk``, an OpenAI model on
``openai-codex`` (the pairs ``sandbox/coder/harness.py`` ``HARNESS_ENDPOINTS`` maps to ``None``).
Every other pairing, and every member on our own harness ``auto_research``, reads no login and
passes none: :func:`resolve_credential` never looks at one for them.

- **Claude**: the login is ``CLAUDE_CODE_OAUTH_TOKEN``, a long-lived token ``claude setup-token``
  prints (code.claude.com/docs/en/authentication, "Generate a long-lived token"). Claude Code ranks
  ``ANTHROPIC_API_KEY`` above it ("Authentication precedence"), so a child on the login gets the
  token and no key variable (``sandbox.agent_env.agent_env_names(credential=...)``).
- **Codex**: the login is the ``auth.json`` that ``CODEX_HOME=<home> codex login --device-auth``
  writes (learn.chatgpt.com/docs/auth), kept in :func:`codex_login_home`. Each session gets a copy
  (:func:`seed_codex_home`); Codex refreshes its tokens in that copy and a newer ``last_refresh`` is
  written back under a lock (:func:`write_back_codex_login`): "Do not share the same file across
  concurrent jobs", seed only if missing, write back the refreshed file
  (learn.chatgpt.com/docs/auth/ci-cd-auth). A login staler than ``codex_login_refresh_days`` is
  refreshed once at launch in one jailed app-server (:func:`check_harness_logins`).

A login the subscription refuses (401/403: for the process; a usage limit: until its reset) is
blocked here (:func:`refuse_login`), so the next :func:`resolve_credential` gives the key. The state
is process-wide, as the key pool's is, and cleared with it (``models.keys.reset_pools``). Names only
reach the ledger (``Credential.label``, ``Credential.billed``), never a value.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: The variable each vendor's official harness reads its login from (Codex's is a file instead).
LOGIN_VARIABLES: Mapping[str, str] = {"anthropic": "CLAUDE_CODE_OAUTH_TOKEN"}

#: The provider whose official harness keeps its login in a file (:func:`codex_login_home`).
CODEX_PROVIDER = "openai"
#: The file a Codex login lives in, inside its ``CODEX_HOME``.
CODEX_AUTH_FILE = "auth.json"

#: ``Credential.label`` of a login; the keys keep the pool's labels (``primary``, ``fallback1``).
LOGIN = "login"
#: ``Credential.billed``: the subscription the login belongs to, or the API's metered account.
SUBSCRIPTION, API = "subscription", "api"

#: ``refuse_login`` reasons: a login the vendor no longer accepts (401/403), and one at its usage limit.
UNAUTHORIZED, USAGE_LIMIT = "unauthorized", "usage_limit"

_ABSENT = object()


def official_pairing(provider: str, harness: str | None) -> bool:
    """Whether ``provider`` on ``harness`` is a model on its own vendor's official harness."""
    from auto_research.sandbox.coder.harness import HARNESS_ENDPOINTS

    return HARNESS_ENDPOINTS.get((str(provider), str(harness or "")), _ABSENT) is None


def official_harness(member: Any) -> bool:
    """Whether ``member`` (a ``RoleModelConfig``) runs on its own vendor's official harness: the only
    pairing that takes a login. A member naming no harness runs ``auto_research`` and takes none."""
    return official_pairing(member.provider, member.harness)


@dataclass(frozen=True)
class Credential:
    """What a harness process authenticates with. ``label`` (``login``, ``primary``, ``fallback1``)
    and ``billed`` (``subscription``, ``api``) are names a ledger line may carry; ``env`` holds the
    variables the caller puts into the child (the Claude token, or the live key under its variable;
    ``{}`` for a Codex login, which is a file); ``login_file`` is the Codex login a session copies."""

    label: str
    billed: str
    env: Mapping[str, str] = field(default_factory=dict, repr=False)  # a token or a key: never printed
    login_file: Path | None = None

    @property
    def login(self) -> bool:
        return self.label == LOGIN


# -- refused logins (process-wide, cleared by ``models.keys.reset_pools``) --

_BLOCKED: dict[str, float | None] = {}  # provider → blocked until (epoch seconds), None: for the process
_LOCK = threading.Lock()


def refuse_login(provider: str, *, reason: str, resets_at: float | None = None) -> None:
    """The vendor refused ``provider``'s login: ``unauthorized`` (401/403) blocks it for the process;
    ``usage_limit`` until ``resets_at`` (epoch seconds; ``None``: for the process)."""
    if reason not in (UNAUTHORIZED, USAGE_LIMIT):
        raise ValueError(f"unknown login refusal {reason!r}")
    until = float(resets_at) if reason == USAGE_LIMIT and resets_at is not None else None
    with _LOCK:
        _BLOCKED[provider] = until


def login_blocked(provider: str) -> bool:
    """Whether ``provider``'s login is refused now (a usage limit past its reset no longer is)."""
    with _LOCK:
        if provider not in _BLOCKED:
            return False
        until = _BLOCKED[provider]
        if until is not None and until <= time.time():
            del _BLOCKED[provider]
            return False
        return True


def clear_logins() -> None:
    """Forget every refusal (``models.keys.reset_pools``)."""
    with _LOCK:
        _BLOCKED.clear()


def release_login(provider: str) -> None:
    """Forget ``provider``'s refusal (one entry of the process-wide table; ``tests/conftest.py``'s
    per-run tables release what a test left behind through it)."""
    with _LOCK:
        _BLOCKED.pop(provider, None)


# -- the Codex login file --


def codex_login_home() -> Path:
    """The ``CODEX_HOME`` the user's Codex login lives in: ``<runtime_dir>/logins/openai-codex``
    (made once by ``CODEX_HOME=<it> codex login --device-auth``)."""
    from auto_research.env import runtime_data_dir

    return runtime_data_dir() / "logins" / "openai-codex"


def _codex_login_file() -> Path | None:
    path = codex_login_home() / CODEX_AUTH_FILE
    return path if path.is_file() else None


def _last_refresh(path: Path) -> datetime | None:
    """An ``auth.json``'s ``last_refresh`` (``None`` when it holds none or does not parse)."""
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("last_refresh")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(value, str):
        return None
    # Codex writes chrono's RFC 3339 (up to nanoseconds, a trailing Z): trimmed to what Python reads.
    text = re.sub(r"(\.\d{6})\d+", r"\1", value.strip()).replace("Z", "+00:00")
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def _has_tokens(path: Path) -> bool:
    try:
        tokens = json.loads(path.read_text(encoding="utf-8")).get("tokens")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(tokens, dict) and bool(tokens.get("refresh_token") or tokens.get("access_token"))


@contextlib.contextmanager
def _login_lock(home: Path):
    """An exclusive ``fcntl`` lock beside the login file (one writer at a time across processes)."""
    home.mkdir(parents=True, exist_ok=True)
    fd = os.open(home / ".auth.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def seed_codex_home(home: Path) -> Path:
    """Copy the user's Codex login into a session's ``CODEX_HOME`` (``home``), mode 0600; the copy."""
    source = codex_login_home() / CODEX_AUTH_FILE
    target = Path(home) / CODEX_AUTH_FILE
    Path(home).mkdir(parents=True, exist_ok=True)
    with _login_lock(codex_login_home()):
        data = source.read_bytes()
    target.unlink(missing_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    return target


def write_back_codex_login(home: Path) -> bool:
    """A session's copy refreshed by Codex (its ``last_refresh`` newer than the login's, its tokens
    still there) replaces the user's login, atomically under the lock; whether it wrote."""
    copy = Path(home) / CODEX_AUTH_FILE
    if not copy.is_file() or not _has_tokens(copy):
        return False
    refreshed = _last_refresh(copy)
    if refreshed is None:
        return False
    login_home = codex_login_home()
    login = login_home / CODEX_AUTH_FILE
    with _login_lock(login_home):
        current = _last_refresh(login) if login.is_file() else None
        if current is not None and refreshed <= current:
            return False
        temporary = login.with_name(f".{login.name}.{os.getpid()}.tmp")
        temporary.unlink(missing_ok=True)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(copy.read_bytes())
        temporary.replace(login)
    return True


def retire_codex_copy(home: Path) -> bool:
    """A session's copy of the login (in its ``CODEX_HOME``, ``home``) written back
    (:func:`write_back_codex_login`) and then removed, so no refresh token stays where the session
    was; whether it wrote back. Run at a session's close, and before a home is reused (a copy a dead
    process left)."""
    wrote = write_back_codex_login(home)
    (Path(home) / CODEX_AUTH_FILE).unlink(missing_ok=True)
    return wrote


def codex_login_stale(path: Path, days: float) -> bool:
    """Whether the login at ``path`` was last refreshed more than ``days`` ago (or never says)."""
    stamp = _last_refresh(Path(path))
    return stamp is None or (datetime.now(UTC) - stamp).total_seconds() > float(days) * 86400


def codex_login_refresh_days() -> float:
    """``codex_login_refresh_days`` (orchestration.yaml, default 4): a Codex login older than this is
    refreshed once at launch."""
    from auto_research.env import _orch_config

    try:
        value = float(_orch_config().get("codex_login_refresh_days", 4))
    except (TypeError, ValueError):
        return 4.0
    return value if value > 0 else 4.0


# -- the credential --


def _login_present(member: Any) -> tuple[dict[str, str], Path | None] | None:
    """The login of a member on its own vendor's official harness, when present: the variables its
    child gets and the Codex login file. Read only for such a member (the caller checked)."""
    variable = LOGIN_VARIABLES.get(member.provider)
    if variable is not None:
        value = (os.environ.get(variable) or "").strip()
        return ({variable: value}, None) if value else None
    if member.provider == CODEX_PROVIDER:
        path = _codex_login_file()
        return ({}, path) if path is not None else None
    return None


def key_credential(member: Any) -> Credential:
    """The member's live API key (``models.keys.resolve_key``, the pool's label) under its variable."""
    from auto_research.models.keys import env_var_names, resolve_key

    name = member.key_env or env_var_names(member.provider)[0]
    value, label = resolve_key(member.provider, name)
    label = label if label.startswith("fallback") else "primary"
    return Credential(label=label, billed=API, env={name: value} if value else {})


def resolve_credential(member: Any) -> Credential:
    """What ``member``'s harness process authenticates with: its vendor's login when it runs on its
    own vendor's official harness, the login is present and not refused; else its live key."""
    if official_harness(member) and not login_blocked(member.provider):
        found = _login_present(member)
        if found is not None:
            env, path = found
            return Credential(label=LOGIN, billed=SUBSCRIPTION, env=env, login_file=path)
    return key_credential(member)


# -- the launch check --


def _members() -> list[tuple[str, Any]]:
    from auto_research.models.registry import load_registry

    registry = load_registry()
    return [(role, member) for role, group in sorted(registry.config.roles.items()) for member in group.members]


def check_harness_logins() -> None:
    """Launch check ``harness_logins`` (after ``api_key_fallbacks``): for every member on its own
    vendor's official harness (unit members and the coder), a set-but-blank login variable is refused,
    a Codex ``auth.json`` that does not parse or holds no ``tokens`` is refused, a member with neither
    login nor key is refused; a Codex login staler than ``codex_login_refresh_days`` is refreshed once
    (:func:`refresh_codex_login`). Other pairings read no login."""
    from auto_research.models.keys import env_var_names, reset_pools

    reset_pools()  # the launch, not an earlier import, fixes what the pools read (as ``api_key_fallbacks``)
    problems: list[str] = []
    stale = False
    login_only: list[str] = []  # the matched Codex members a failed refresh would leave with no credential
    for role, member in _members():
        if not official_harness(member):
            continue
        who = f"role {role}, member {member.name} ({member.provider} on {member.harness})"
        key_var = member.key_env or env_var_names(member.provider)[0]
        login = False
        variable = LOGIN_VARIABLES.get(member.provider)
        if variable is not None:
            raw = os.environ.get(variable)
            if raw is not None and not raw.strip():
                problems.append(f"{variable} is set but blank ({who}): unset it or give it the token "
                                "`claude setup-token` prints")
                continue
            login = bool(raw)
        elif member.provider == CODEX_PROVIDER:
            path = codex_login_home() / CODEX_AUTH_FILE
            if path.is_file():
                try:
                    tokens = json.loads(path.read_text(encoding="utf-8")).get("tokens")
                except (OSError, ValueError, AttributeError):
                    tokens = None
                    problems.append(f"the Codex login {path} ({CODEX_AUTH_FILE}) does not parse ({who}): "
                                    f"log in again with `CODEX_HOME={path.parent} codex login --device-auth`")
                    continue
                if not isinstance(tokens, dict):
                    problems.append(f"the Codex login {path} ({CODEX_AUTH_FILE}) holds no ChatGPT tokens ({who}): "
                                    f"log in with `CODEX_HOME={path.parent} codex login --device-auth`")
                    continue
                login = True
                stale = stale or codex_login_stale(path, codex_login_refresh_days())
        key = bool(key_credential(member).env)
        if login and not key and member.provider == CODEX_PROVIDER:
            login_only.append(who)
        if not login and not key:
            how = (f"set {variable}" if variable else
                   f"log in with `CODEX_HOME={codex_login_home()} codex login --device-auth`")
            problems.append(f"{key_var} is not set and no login is present ({who}): set {key_var} or {how}")
    if problems:
        raise RuntimeError("; ".join(problems))
    if not stale:
        return
    try:
        refresh_codex_login()
    except Exception as exc:  # noqa: BLE001 — refused, or a caution, by whether a key stands behind it
        if login_only:
            raise RuntimeError(f"{exc}; it is the only credential of {'; '.join(login_only)}") from exc
        from auto_research.preflight import PreflightWarning

        raise PreflightWarning(f"{exc}; every member on it has a key, which a refused login fails over "
                               "to") from exc


def refresh_codex_login() -> None:
    """Refresh the user's Codex login once: one app-server, jailed over the login home and nothing
    else of ours, asked ``account/read {refreshToken: true}`` (the app-server's documented proactive
    refresh), under the login's lock, so no session copies a file mid-write. The app-server is the one
    ``sandbox.coder.codex_bin.resolve_codex_bin`` names (``$CODEX_BIN``, else the SDK's). Raises
    when Codex does not refresh it. Not yet run against a real login (the live probe comes later)."""
    from openai_codex.client import CodexClient, CodexConfig

    from auto_research.sandbox import jail
    from auto_research.sandbox.coder.codex_bin import resolve_codex_bin

    home = codex_login_home()
    launch = jail.private_tmp("codex-login", home)
    probe_home = launch / "home"
    probe_home.mkdir(exist_ok=True)
    policy = jail.JailPolicy(rw=(str(home), str(probe_home)), network=True, home=str(probe_home),
                             home_at=jail.JAIL_HOME_AT, label="codex-login",
                             tmp=str(jail.private_tmp("codex-login-tmp", home)))
    launcher = jail.launcher(launch / "codex-login", resolve_codex_bin(), policy,
                             pass_env=("PATH", "HOME", "CODEX_HOME", "SSL_CERT_FILE", "SSL_CERT_DIR",
                                       "CODEX_CA_CERTIFICATE", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"))
    env = {"CODEX_HOME": str(home)}
    overrides = ('cli_auth_credentials_store="file"', 'forced_login_method="chatgpt"',
                 "features.plugins=false", "features.apps=false")
    with _login_lock(home):
        client = CodexClient(config=CodexConfig(codex_bin=str(launcher), env=env, cwd=str(probe_home),
                                                config_overrides=overrides),
                             approval_handler=lambda *_: {})
        try:
            client.start()
            client.initialize()
            client.account_read({"refreshToken": True})
            if codex_login_stale(home / CODEX_AUTH_FILE, codex_login_refresh_days()):
                raise RuntimeError("Codex answered without refreshing it")
        except Exception as exc:  # noqa: BLE001 — named for the human (the caller refuses or warns)
            raise RuntimeError(f"the Codex login in {home} could not be refreshed ({exc}): log in again "
                               f"with `CODEX_HOME={home} codex login --device-auth`") from exc
        finally:
            client.close()
            shutil.rmtree(probe_home, ignore_errors=True)


__all__ = [
    "API", "CODEX_AUTH_FILE", "CODEX_PROVIDER", "LOGIN", "LOGIN_VARIABLES", "SUBSCRIPTION", "UNAUTHORIZED",
    "USAGE_LIMIT", "Credential", "check_harness_logins", "clear_logins", "codex_login_home",
    "codex_login_refresh_days", "codex_login_stale", "key_credential", "login_blocked", "official_harness",
    "official_pairing", "refresh_codex_login", "refuse_login", "release_login", "resolve_credential",
    "retire_codex_copy",
    "seed_codex_home", "write_back_codex_login",
]

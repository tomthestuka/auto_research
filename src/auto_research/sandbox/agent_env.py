"""The variables an SDK process acting for a model member keeps (Phase 3 step 3, L1e; CLAUDE.md §9.6).

An SDK (the Claude Agent SDK, the Codex app-server client) starts its CLI from this process's whole
``os.environ`` overlaid with what the caller hands it, and this process holds every ``.env`` key:
other vendors', Telegram's, LangSmith's, Tavily's. :func:`agent_env_names` is the pass-list
``jail.launcher(pass_env=...)`` keeps; every other variable is unset before ``bwrap`` runs. Names
only, never a value: the launcher script and the ledger may show this list.

One helper for the author harnesses (``coder/claude_sdk.py``, ``coder/codex_sdk.py``) and the SDK
unit runtimes (rows AC, AO).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from auto_research.sandbox.runner import _INI_BASE_VARS

#: Identity, locale, proxy and the home (the clean base an activation is sourced with,
#: ``runner._INI_BASE_VARS``), the search path, the login shell an SDK's command tool runs, and the
#: CA bundles a TLS-inspecting proxy needs (paths, not secrets; Codex reads ``CODEX_CA_CERTIFICATE``
#: first). A bundle file is seen only where the jail's reach holds it.
_BASE = (*_INI_BASE_VARS, "PATH", "SHELL", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
         "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "CODEX_CA_CERTIFICATE")

#: Per runtime, what the SDK or this runtime sets for its CLI whatever the caller: the Claude SDK
#: marks its CLI as an SDK session and (0.2.160+) asks it for the session-state frames its query
#: reads (``subprocess_cli.connect``); the Codex backend points the app-server at a settings home
#: inside the jail.
_HARNESS = {
    "claude-agent-sdk": ("CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION",
                         "CLAUDE_CODE_SDK_READS_SESSION_STATE"),
    "openai-codex": ("CODEX_HOME",),
}

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def agent_env_names(member: Any, sets: Iterable[str] = (), *, credential: Any = None) -> tuple[str, ...]:
    """The variable names an SDK process for ``member`` (a ``RoleModelConfig``) keeps, sorted.

    - identity, locale, proxy and CA bundles, ``PATH``, ``HOME``, ``SHELL``;
    - the member's key variable (``key_env``, else its provider's standard one) and its provider's
      base-URL variable. The key is handed over under that name: a rotated or fallback key is
      copied into it by the caller (``models.keys.resolve_key``), so a ``*_FALLBACK`` variable is
      never passed;
    - under a login (``credential``, a ``models.logins.Credential`` whose label is ``login``) the key
      variable is left out and the vendor's login variable named instead (Claude's
      ``CLAUDE_CODE_OAUTH_TOKEN``; Codex's login is a file, so none): Claude Code ranks
      ``ANTHROPIC_API_KEY`` above the token (code.claude.com/docs/en/authentication, "Authentication
      precedence"), so the key must not reach a child on the login. A member not on its own vendor's
      official harness never names a login variable (row AUTH);
    - the runtime's switches for ``member.harness`` (:data:`_HARNESS`);
    - ``sets``: the names of the variables the caller puts into the child's environment itself (an
      activation's, the private folders', an escalation token's). Each must be a value the caller
      chose, never a copy of this process's environment. A name that is not a plain variable name
      (an exported shell function, ``BASH_FUNC_x%%``) is left out: ``jail.launcher`` takes names only.
    """
    from auto_research.models.keys import env_var_names
    from auto_research.models.logins import LOGIN_VARIABLES, official_harness

    provider = str(member.provider)
    key = member.key_env or env_var_names(provider)[0]
    login = credential is not None and getattr(credential, "login", False) and official_harness(member)
    names = {*_BASE, f"{provider.upper()}_BASE_URL", *_HARNESS.get(member.harness or "", ())}
    if login:
        names.update(name for name in (LOGIN_VARIABLES.get(provider),) if name)
    else:
        names.add(key)
    names.update(name for name in sets if _NAME.fullmatch(name))
    return tuple(sorted(names))

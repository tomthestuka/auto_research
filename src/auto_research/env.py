"""Launch-time environment validation and config-derived paths.

``check_required_env()`` is called at startup before any SDK clients are
constructed. It loads the project ``.env`` via python-dotenv, then validates
required keys derived from .env.example shape.

``runtime_data_dir()`` reads the runtime data directory from
config/orchestration.yaml so the path is not duplicated across env and config.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple

from dotenv import dotenv_values, load_dotenv

from auto_research.config_paths import load_yaml, models_yaml, orchestration_yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
# The secrets file stays with the repository whatever a run is configured with: an API key is a
# property of the machine, not of the experiment, and copying one into a per-run directory would
# multiply the number of places a key can be left behind.
_ENV_FILE = _REPO_ROOT / ".env"

# Each tuple is a group of aliases; at least one must be set. These are the keys every run needs
# whatever models it is configured with; the model keys are derived from `models.yaml` instead
# (``_model_key_groups``), so a run requires exactly the vendors it actually calls.
_REQUIRED: tuple[tuple[str, ...], ...] = (
    ("ADS_DEV_KEY", "ADS_API_TOKEN"),
    ("TAVILY_API_KEY",),
)

# Additional spellings a vendor also accepts, beyond its standard `<PROVIDER>_API_KEY`. Only what
# cannot be derived lives here — see `provider_key_aliases`.
_PROVIDER_EXTRA_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "google": ("GEMINI_API_KEY",),
}


def provider_key_aliases(provider: str) -> tuple[str, ...]:
    """The env variables that satisfy ``provider``, its standard name first.

    Used when a member does not name a `key_env` explicitly. A member's own `key_env` always
    wins, which is how a harness points at a plan-specific endpoint with a differently-named
    variable.

    The standard name is **derived by the same function the key pool and the author harnesses
    use** (`models.keys.env_var_names`), not restated in a table here. A table that merely repeats
    a format rule is a place for two readers to disagree, and on 2026-09-12 they did: this module
    derived `DEEPSEEK_API_KEY` for a coder member carrying no `key_env`, while `CodexBackend`
    derived nothing — so the launch check passed on exactly the variable the author never
    received, and every Codex turn 401'd. One deriver, so that cannot recur.

    An unrecognised provider string yields nothing, as before: the roles' YAML is read raw here,
    so a name no adapter implements must not conjure a requirement out of a format rule.
    """
    from typing import get_args

    from auto_research.models.keys import env_var_names
    from auto_research.models.types import ProviderName

    if provider not in get_args(ProviderName):
        return ()
    return (env_var_names(provider)[0], *_PROVIDER_EXTRA_KEY_ALIASES.get(provider, ()))

#: The alias standing for the Codex login file in a required-key group (row AUTH): a member on its own
#: vendor's official harness is satisfied by its login, and Codex's is a file, not a variable.
CODEX_LOGIN_ALIAS = "a Codex login"


def _login_aliases(provider: str, harness: Any) -> tuple[str, ...]:
    """The login that also satisfies a member's key: only on its own vendor's official harness."""
    from auto_research.models.logins import CODEX_PROVIDER, LOGIN_VARIABLES, official_pairing

    if not official_pairing(provider, harness if isinstance(harness, str) else None):
        return ()
    if provider in LOGIN_VARIABLES:
        return (LOGIN_VARIABLES[provider],)
    return (CODEX_LOGIN_ALIAS,) if provider == CODEX_PROVIDER else ()


def _alias_set(alias: str) -> bool:
    if alias == CODEX_LOGIN_ALIAS:
        from auto_research.models.logins import CODEX_AUTH_FILE, codex_login_home

        return (codex_login_home() / CODEX_AUTH_FILE).is_file()
    return bool(os.environ.get(alias))


# Kept so a config that cannot be read still demands the historical set rather than nothing.
_FALLBACK_MODEL_KEYS: tuple[tuple[str, ...], ...] = (
    ("ANTHROPIC_API_KEY",),
    ("OPENAI_API_KEY",),
    ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
)


def _model_key_groups() -> tuple[tuple[tuple[str, ...], ...], dict[tuple[str, ...], str]]:
    """The key variables ``config/models.yaml`` implies, with who needs each.

    A run calls exactly the members its roles name, so requiring a key for a provider nobody is
    configured with fails a perfectly good launch, and *not* requiring one a member does name
    (the vendor keys the coder harnesses use, `key_env`) lets the run die later inside a
    subprocess instead of at launch. Both directions are wrong in the same way: the requirement
    belongs to the configuration, not to a list written once.

    Returns the alias groups to require and, for each, a human-readable note naming the roles
    and members that need it — a missing key is much easier to fix when the message says which
    member wanted it.
    """
    import yaml  # local import — yaml is not needed at module load time

    try:
        with models_yaml().open("r", encoding="utf-8") as stream:
            config = load_yaml(stream) or {}
    except (FileNotFoundError, OSError, yaml.YAMLError):
        return _FALLBACK_MODEL_KEYS, {}

    roles = config.get("roles")
    if not isinstance(roles, dict):
        return _FALLBACK_MODEL_KEYS, {}

    wanted: dict[tuple[str, ...], list[str]] = {}
    for role, group in roles.items():
        members = (group or {}).get("members") if isinstance(group, dict) else None
        for member in members or []:
            if not isinstance(member, dict):
                continue
            explicit = member.get("key_env")
            aliases = (
                (str(explicit),)
                if explicit
                else provider_key_aliases(str(member.get("provider") or ""))
            )
            if not aliases:
                continue
            aliases = (*aliases, *_login_aliases(str(member.get("provider") or ""), member.get("harness")))
            label = f"{role}/{member.get('name') or member.get('model') or '?'}"
            wanted.setdefault(aliases, []).append(label)

    if not wanted:
        return _FALLBACK_MODEL_KEYS, {}
    notes = {aliases: ", ".join(sorted(set(users))) for aliases, users in wanted.items()}
    return tuple(wanted), notes


def load_env_file() -> None:
    """Load the repository's ``.env`` into this process's environment (python-dotenv, ``override=False``: a
    variable the process already holds is kept). The one load: :func:`check_required_env` reads the keys after
    it, and ``run_research`` calls it before it builds the human channel, whose connector reads its variables
    at construction ([F31])."""
    load_dotenv(_ENV_FILE, override=False)


def check_required_env() -> None:
    """Raise RuntimeError listing every missing required env var.

    Two sources: the keys every run needs (literature sources), and the key variables
    ``config/models.yaml`` implies — one per provider a role is configured with, or the exact
    variable a member names with ``key_env``. Each group is satisfied when any alias in it is set
    and non-empty; a member on its own vendor's official harness is also satisfied by its login
    (``CLAUDE_CODE_OAUTH_TOKEN``, or the Codex login file; row AUTH). Raises before any SDK client
    is constructed, and names the member that wanted each missing key.
    """
    load_env_file()
    model_groups, notes = _model_key_groups()
    missing: list[str] = []
    for group in (*_REQUIRED, *model_groups):
        if any(_alias_set(key) for key in group):
            continue
        label = group[0] if len(group) == 1 else f"{group[0]} (or {group[1]})"
        used_by = notes.get(group)
        missing.append(f"{label} [{used_by}]" if used_by else label)
    if missing:
        raise RuntimeError(
            "Required environment variables are not set. "
            "Copy .env.example to .env and fill in the values.\n"
            "Missing: " + ", ".join(missing)
        )


def env_names_set(names: Iterable[str]) -> set[str]:
    """Which of ``names`` a launch would find set: non-empty in this process's environment, or in the
    ``.env`` :func:`check_required_env` loads (read by python-dotenv's ``dotenv_values``, the same file
    and wheel), with that load's precedence (``override=False``: a variable this process holds, even empty,
    is the one the launch reads). Names only: no value leaves here, and nothing is set in ``os.environ``."""
    wanted = list(names)
    filed = dotenv_values(_ENV_FILE) if _ENV_FILE.is_file() else {}
    return {name for name in wanted if (os.environ.get(name) if name in os.environ else filed.get(name))}


def _orch_config() -> dict:
    try:
        with orchestration_yaml().open("r", encoding="utf-8") as f:
            return load_yaml(f) or {}
    except FileNotFoundError:
        return {}


#: Overrides ``runtime_dir`` for this process and its children (the test suite's isolation, D4).
RUNTIME_DIR_ENV = "AUTO_RESEARCH_RUNTIME_DIR"


def runtime_data_dir() -> Path:
    """Return the runtime data directory from config/orchestration.yaml.

    Key: ``runtime_dir``.  Defaults to ``~/.auto_research`` when absent. ``AUTO_RESEARCH_RUNTIME_DIR``,
    when set, names it instead — resolved per call, so a subprocess (a sandbox REPL, a gate run)
    inherits it.
    """
    override = os.environ.get(RUNTIME_DIR_ENV)
    if override:
        return Path(override).expanduser()
    return Path(_orch_config().get("runtime_dir", "~/.auto_research")).expanduser()


def papers_dir() -> Path:
    """Return the paper artifact directory from config/orchestration.yaml.

    Key: ``papers_dir``.  Defaults to ``<runtime_dir>/papers`` when absent.
    """
    cfg = _orch_config()
    if "papers_dir" in cfg:
        return Path(cfg["papers_dir"]).expanduser()
    return runtime_data_dir() / "papers"


def toolkit_root() -> Path:
    """Return the first declared toolkit's checkout (``toolkit_contract.toolkit``)."""
    from auto_research.toolkit_contract import toolkit

    return toolkit().root


class ProviderRetryPolicy(NamedTuple):
    """Retry budget for transient LLM-provider failures (``provider_retry_*`` keys)."""

    max_retries: int
    base_cooldown_s: float
    max_cooldown_s: float


_RETRY_DEFAULTS = ProviderRetryPolicy(max_retries=8, base_cooldown_s=60.0, max_cooldown_s=600.0)


def provider_retry_policy() -> ProviderRetryPolicy:
    """Transient-provider retry policy from config/orchestration.yaml.

    Keys (the "Internet stability" section): ``provider_retry_max`` (default 8),
    ``provider_retry_base_cooldown_s`` (default 60), ``provider_retry_max_cooldown_s``
    (default 600). A missing or malformed value falls back per-field, so an older
    config keeps working.
    """
    cfg = _orch_config()

    def _read(key: str, fallback, cast):
        try:
            return cast(cfg.get(key, fallback))
        except (TypeError, ValueError):
            return fallback

    return ProviderRetryPolicy(
        max_retries=_read("provider_retry_max", _RETRY_DEFAULTS.max_retries, int),
        base_cooldown_s=_read(
            "provider_retry_base_cooldown_s", _RETRY_DEFAULTS.base_cooldown_s, float
        ),
        max_cooldown_s=_read(
            "provider_retry_max_cooldown_s", _RETRY_DEFAULTS.max_cooldown_s, float
        ),
    )



class ModelCallTimeouts(NamedTuple):
    """The two time limits on one streamed model call attempt (``model_*_timeout_s`` keys)."""

    silence_s: float
    attempt_s: float


_TIMEOUT_DEFAULTS = ModelCallTimeouts(silence_s=120.0, attempt_s=3600.0)


def model_call_timeouts() -> ModelCallTimeouts:
    """The streamed model call's limits from config/orchestration.yaml.

    Keys (the "Internet stability" section): ``model_silence_timeout_s`` (default 120: no byte for
    that long is a dead connection) and ``model_attempt_timeout_s`` (default 3600: the backstop on
    one attempt, covering a whole 128000-token Anthropic answer at 40 tokens/s). Both end the attempt with a transient error; the retry policy above decides
    what follows, an attempt cut by the backstop retried at most once. A missing or malformed
    value falls back per field.
    """
    cfg = _orch_config()

    def _read(key: str, fallback: float) -> float:
        try:
            value = float(cfg.get(key, fallback))
        except (TypeError, ValueError):
            return fallback
        return value if value > 0 else fallback

    return ModelCallTimeouts(
        silence_s=_read("model_silence_timeout_s", _TIMEOUT_DEFAULTS.silence_s),
        attempt_s=_read("model_attempt_timeout_s", _TIMEOUT_DEFAULTS.attempt_s),
    )

def runtime_context_usage_timeout_s() -> float:
    """How long the driver waits for an SDK runtime's own context figure (Claude Code's
    ``get_context_usage``) before it reads the request's own size: ``runtime_context_usage_timeout_s``
    in config/orchestration.yaml (default 10; a missing or malformed value takes the default)."""
    try:
        value = float(_orch_config().get("runtime_context_usage_timeout_s", 10))
    except (TypeError, ValueError):
        return 10.0
    return value if value > 0 else 10.0


class RuntimeTimeouts(NamedTuple):
    """The runtime's own waits, in seconds (the "Runtime waits" keys of config/orchestration.yaml;
    each key's reason in config/DOCS.md). Field → key: :data:`_RUNTIME_TIMEOUT_KEYS`."""

    interrupt_s: float = 30.0
    fork_s: float = 600.0
    claude_hook_s: float = 600.0
    codex_start_s: float = 120.0
    codex_clean_s: float = 10.0
    codex_response_grace_s: float = 5.0
    codex_settle_s: float = 30.0
    door_media_margin_s: float = 600.0
    door_call_id_wait_s: float = 10.0
    store_confirm_s: float = 60.0
    child_close_s: float = 30.0
    shell_start_s: float = 120.0
    store_ready_s: float = 30.0
    store_stop_s: float = 60.0
    store_connect_s: float = 5.0
    store_catalog_retry_s: float = 30.0
    store_statement_s: float = 10.0
    store_s3_attempts: int = 3
    ui_check_s: float = 60.0
    ui_socket_close_s: float = 5.0
    run_launch_wait_s: float = 120.0


_RUNTIME_TIMEOUT_KEYS = {
    "interrupt_s": "runtime_interrupt_timeout_s",
    "fork_s": "runtime_fork_timeout_s",
    "claude_hook_s": "claude_hook_timeout_s",
    "codex_start_s": "codex_start_timeout_s",
    "codex_clean_s": "codex_clean_timeout_s",
    "codex_response_grace_s": "codex_response_grace_s",
    "codex_settle_s": "codex_settle_timeout_s",
    "door_media_margin_s": "door_media_margin_s",
    "door_call_id_wait_s": "door_call_id_wait_s",
    "store_confirm_s": "store_confirm_timeout_s",
    "child_close_s": "child_close_timeout_s",
    "shell_start_s": "shell_start_timeout_s",
    "store_ready_s": "store_ready_timeout_s",
    "store_stop_s": "store_stop_timeout_s",
    "store_connect_s": "store_connect_timeout_s",
    "store_catalog_retry_s": "store_catalog_retry_s",
    "store_statement_s": "store_statement_timeout_s",
    "store_s3_attempts": "store_s3_attempts",
    "ui_check_s": "ui_check_timeout_s",
    "ui_socket_close_s": "ui_socket_close_timeout_s",
    "run_launch_wait_s": "run_launch_wait_s",
}


def runtime_timeouts() -> RuntimeTimeouts:
    """The runtime's own waits from config/orchestration.yaml (:class:`RuntimeTimeouts`, keys in
    :data:`_RUNTIME_TIMEOUT_KEYS`); a missing, malformed or non-positive value takes its field's
    default, per field; a count (``store_s3_attempts``) is read as an int."""
    cfg = _orch_config()
    defaults = RuntimeTimeouts()
    values = {}
    for field, key in _RUNTIME_TIMEOUT_KEYS.items():
        fallback = getattr(defaults, field)
        raw = cfg.get(key, fallback)
        try:
            value = type(fallback)(raw) if not isinstance(raw, bool) else fallback
        except (TypeError, ValueError):
            value = fallback
        values[field] = value if value > 0 else fallback
    return RuntimeTimeouts(**values)


class ContextEditingConfig(NamedTuple):
    """Anthropic provider-native context-editing settings (``context_mgmt_*`` keys).

    The ``clear_tool_uses`` strategy clears the *oldest tool results* — and, with
    ``clear_tool_inputs``, the calls' arguments too — server-side once a
    request crosses ``trigger_tokens`` input tokens, keeping the last ``keep_tool_uses``
    tool results verbatim and clearing at least ``clear_at_least_tokens`` per pass so the
    (unavoidable) prompt-cache invalidation is amortized over enough reclaimed tokens to be
    worth it. It is a context-window pressure valve for long ReAct loops, not a cost lever —
    with prompt caching, raw history is already cheap and any clear breaks the cached prefix.

    Anthropic-only, and BETA. **Live-verified 2026-07-28** (the live cell was retired 2026-12-08: the path is off by ruling B12);
    re-run that whenever the dated beta identifiers move.
    """

    enabled: bool
    beta_header: str
    strategy: str
    trigger_tokens: int
    clear_at_least_tokens: int
    keep_tool_uses: int
    clear_tool_inputs: bool = False
    exclude_tools: tuple[str, ...] = ()


#: Tools whose calls and results stay whole under clearing (human ruling B11, 2026-10-18): the
#: channel texts, which mint no receipt and cannot be read again. Everything receipt-backed, the
#: report tools and `view_receipt` may be cleared. The provider's tool-search tool joins them in the
#: adapter, since a discovered tool stays callable only while its discovery blocks survive.
CONTEXT_EDITING_EXCLUDED_TOOLS: tuple[str, ...] = ("message", "wait_for_reply")

_CONTEXT_EDITING_DEFAULTS = ContextEditingConfig(
    enabled=False,
    beta_header="context-management-2025-06-27",
    strategy="clear_tool_uses_20250919",
    trigger_tokens=120000,
    clear_at_least_tokens=20000,
    keep_tool_uses=3,
    clear_tool_inputs=False,
    exclude_tools=CONTEXT_EDITING_EXCLUDED_TOOLS,
)


def context_editing_config() -> ContextEditingConfig:
    """Anthropic context-editing policy from config/orchestration.yaml.

    Keys: ``context_mgmt_enabled`` (default False — a config lacking the key keeps the
    non-beta path, byte-identical to before), ``context_mgmt_trigger_tokens`` (default
    120000), ``context_mgmt_clear_at_least_tokens`` (default 20000), ``context_mgmt_keep_tool_uses``
    (default 3), ``context_mgmt_clear_tool_inputs`` (a boolean, default False; true clears the
    calls' arguments with their results), ``context_mgmt_exclude_tools`` (a list of names, default
    :data:`CONTEXT_EDITING_EXCLUDED_TOOLS`). The protocol strings ``context_mgmt_beta_header`` and ``context_mgmt_strategy``
    are also overridable here (they carry Anthropic's dated beta identifiers, updatable without
    code when Anthropic bumps them) but default in code and stay out of the sample config to
    keep it clean. Missing/malformed values fall back per-field, so an older config keeps working.
    """
    cfg = _orch_config()

    def _read(key: str, fallback, cast):
        try:
            return cast(cfg.get(key, fallback))
        except (TypeError, ValueError):
            return fallback

    return ContextEditingConfig(
        enabled=bool(cfg.get("context_mgmt_enabled", _CONTEXT_EDITING_DEFAULTS.enabled)),
        beta_header=_read(
            "context_mgmt_beta_header", _CONTEXT_EDITING_DEFAULTS.beta_header, str
        ),
        strategy=_read("context_mgmt_strategy", _CONTEXT_EDITING_DEFAULTS.strategy, str),
        trigger_tokens=_read(
            "context_mgmt_trigger_tokens", _CONTEXT_EDITING_DEFAULTS.trigger_tokens, int
        ),
        clear_at_least_tokens=_read(
            "context_mgmt_clear_at_least_tokens",
            _CONTEXT_EDITING_DEFAULTS.clear_at_least_tokens,
            int,
        ),
        keep_tool_uses=_read(
            "context_mgmt_keep_tool_uses", _CONTEXT_EDITING_DEFAULTS.keep_tool_uses, int
        ),
        # A real boolean only: `bool("false")` is True.
        clear_tool_inputs=(
            value
            if isinstance(value := cfg.get("context_mgmt_clear_tool_inputs"), bool)
            else _CONTEXT_EDITING_DEFAULTS.clear_tool_inputs
        ),
        exclude_tools=_read(
            "context_mgmt_exclude_tools", _CONTEXT_EDITING_DEFAULTS.exclude_tools, _tool_names
        ),
    )


def _tool_names(value: Any) -> tuple[str, ...]:
    """A configured list of tool names: one string is one name (never its letters); a list keeps
    its string entries; anything else raises, so the reader falls back to the default."""
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list | tuple):
        return tuple(v for v in value if isinstance(v, str) and v)
    raise TypeError(f"not a list of tool names: {value!r}")


class ToolSearchConfig(NamedTuple):
    """Provider-native tool-search / deferred-tool-loading policy.

    Toolkit tool definitions are withheld from the model's context until it discovers them
    through the provider's server-side search tool, which appends the definition inline in
    the conversation **tail** and so leaves the cached prefix intact. Harness tools stay
    resident (at least one non-deferred tool is required by both providers).

    Anthropic (``tool_search_tool_bm25_20251119``) hides a deferred tool entirely; OpenAI
    (``tool_search``, gpt-5.4+) keeps its name and description resident and withholds only
    the parameter schema. Google has no equivalent and keeps today's fully-loaded behaviour.

    BM25 over embeddings is deliberate: the injected tool catalogue already gives the model
    the exact tool name, so search runs as an exact-name lookup rather than the semantic
    recall regime tool-retrieval benchmarks show models failing at.

    **Live-verified 2026-07-28 on both providers** (``tests/test_live_tool_search.py``): resident
    input fell 19,074 → 3,789 tokens on OpenAI and 35,208 → 9,003 on Anthropic against the real
    manifest, the model searched rather than stalling, and an expanded definition lands inside
    the conversation cache breakpoint (so it is cache-read on every later turn). Ships enabled.
    """

    enabled: bool
    anthropic_tool: str
    openai_tool: str


_TOOL_SEARCH_DEFAULTS = ToolSearchConfig(
    enabled=False,
    anthropic_tool="tool_search_tool_bm25_20251119",
    openai_tool="tool_search",
)


def tool_search_config() -> ToolSearchConfig:
    """Tool-search policy from config/orchestration.yaml.

    Keys: ``tool_search_enabled`` (default False — a config lacking the key keeps every tool
    resident, byte-identical to before). The provider tool-type strings
    ``tool_search_anthropic_tool`` / ``tool_search_openai_tool`` carry dated provider
    identifiers and are overridable without a code change; they default in code and stay out
    of the sample config to keep it clean. Missing/malformed values fall back per-field.
    """
    cfg = _orch_config()

    def _read(key: str, fallback, cast):
        try:
            return cast(cfg.get(key, fallback))
        except (TypeError, ValueError):
            return fallback

    return ToolSearchConfig(
        enabled=bool(cfg.get("tool_search_enabled", _TOOL_SEARCH_DEFAULTS.enabled)),
        anthropic_tool=_read(
            "tool_search_anthropic_tool", _TOOL_SEARCH_DEFAULTS.anthropic_tool, str
        ),
        openai_tool=_read("tool_search_openai_tool", _TOOL_SEARCH_DEFAULTS.openai_tool, str),
    )


class CompactionConfig(NamedTuple):
    """When the runtime compacts a unit's conversation (B5b; ``compaction_*`` keys).

    One mechanism for every vendor (``harness.context``); provider server compaction is off. Beside
    the forced trigger (window less the output reserve less a margin) and the turn boundary, a
    compaction runs when the cache is already cold: idle longer than ``cache_ttl_s`` of the member's
    provider (``default`` for one not listed), or a key rotation, and a prompt of at least
    ``cold_min_tokens``. The record a compaction builds (user rulings 2026-12-01) keeps the last
    ``index_entries`` calls as index lines (older ones fold into one count line) and the last
    ``recent_team_messages`` texts with the team word for word, and is at most
    ``record_cap_tokens`` tokens; it lists the newest ``texts_lines`` texts shown and closed coding
    links one line each. ``view_receipt`` shows the newest ``provenance_lines`` calls of a result's
    provenance, then the first ``provenance_origins`` of its origins.
    """

    enabled: bool
    cache_ttl_s: dict[str, float] = {"default": 300.0}
    cold_min_tokens: int = 20_000
    record_cap_tokens: int = 40_000
    index_entries: int = 200
    recent_team_messages: int = 20
    texts_lines: int = 50
    provenance_lines: int = 30
    provenance_origins: int = 30


_COMPACTION_DEFAULTS = CompactionConfig(enabled=False)


def compaction_config() -> CompactionConfig:
    """Compaction policy from config/orchestration.yaml.

    Keys: ``compaction_enabled`` (a boolean, default False — a config lacking it compacts nothing),
    ``compaction_cache_ttl_s`` (seconds by provider, with ``default``; default 300 for every
    provider), ``compaction_cold_min_tokens`` (default 20,000), ``compaction_record_cap_tokens``
    (default 40,000), ``compaction_index_entries`` (default 200), ``compaction_recent_team_messages``
    (default 20), ``compaction_texts_lines`` (default 50), ``view_receipt_provenance_lines`` (default
    30), ``view_receipt_provenance_origins`` (default 30); a value that does not read as a whole number takes its default.
    """
    cfg = _orch_config()
    enabled = cfg.get("compaction_enabled")
    ttl = dict(_COMPACTION_DEFAULTS.cache_ttl_s)
    raw = cfg.get("compaction_cache_ttl_s")
    if isinstance(raw, dict):
        for key, value in raw.items():
            try:
                ttl[str(key)] = float(value)
            except (TypeError, ValueError):
                continue

    def whole(key: str, default: int) -> int:
        value = cfg.get(key, default)
        if isinstance(value, bool):  # ``true`` is no count
            return default
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return default

    d = _COMPACTION_DEFAULTS
    return CompactionConfig(
        enabled=enabled if isinstance(enabled, bool) else d.enabled,
        cache_ttl_s=ttl,
        cold_min_tokens=whole("compaction_cold_min_tokens", d.cold_min_tokens),
        record_cap_tokens=whole("compaction_record_cap_tokens", d.record_cap_tokens),
        index_entries=whole("compaction_index_entries", d.index_entries),
        recent_team_messages=whole("compaction_recent_team_messages", d.recent_team_messages),
        texts_lines=whole("compaction_texts_lines", d.texts_lines),
        provenance_lines=whole("view_receipt_provenance_lines", d.provenance_lines),
        provenance_origins=whole("view_receipt_provenance_origins", d.provenance_origins),
    )


def react_grace_rounds() -> int:
    """Rounds a role gets to summarise after its ReAct budget runs out (``react_grace_rounds``).

    CLAUDE.md §2b: exhausting a cap is not an exit. A loop that hits its budget is not finished —
    it is out of time — so it is told so and given a bounded window to compose and file. Failing
    to file inside that window is **fatal to the run**, because the alternative is the silent
    unfiled return that discarded a completed 14-quantity reproduction (2026-09-15) and that the
    ledger could not distinguish from a role never asked to run.

    The same window opens at the absolute ceiling (``react_loop_absolute_cap``), counted in model
    turns (ruling D4, 2026-10-18); 0 means a terminal loop fails at the cap with no window.
    Applies only where a terminal tool exists. A loop with no terminal tool (the co-lead's review,
    ``drive_authoring``) has no exit to force and its exhaustion is a legitimate end.
    """
    cfg = _orch_config()
    try:
        value = int(cfg.get("react_grace_rounds", 20))
    except (TypeError, ValueError):
        return 20
    return value if value >= 0 else 20


def coder_wait_limits_s() -> tuple[int, int, int]:
    """``(floor, default, max)`` seconds for the lead's blocking ``wait_coder``.

    Keys ``coder_wait_floor_s`` / ``coder_wait_default_s`` / ``coder_wait_max_s``. A requested
    timeout below the floor is RAISED to it rather than refused: a refusal comes back at once and
    costs the lead a model turn, which is how a poll limit only moved the spam onto other tools
    (slot 6, 2026-09-15: 114 refused polls, 47 mid-turn steers and 31 refused submits at a 3-10 s
    cadence). This is the shape Codex's ``wait_agent`` uses (clamp up to a minimum, error only
    above the maximum). Read at call time, so a config edit takes effect on the next wait.

    A malformed value falls back to its default; the three are then ordered so that
    ``floor <= default <= max`` always holds.
    """
    cfg = _orch_config()

    def _read(key: str, fallback: int) -> int:
        try:
            value = int(cfg.get(key, fallback))
        except (TypeError, ValueError):
            return fallback
        return value if value > 0 else fallback

    floor = _read("coder_wait_floor_s", 60)
    maximum = max(_read("coder_wait_max_s", 1800), floor)
    default = min(max(_read("coder_wait_default_s", 300), floor), maximum)
    return floor, default, maximum


def sandbox_call_timeout_default() -> int:
    """Global default sandbox per-tool-call timeout (seconds) from config/orchestration.yaml.

    Key: ``sandbox_call_timeout_s`` (default 300). This is the protective short cap a tool
    call is SIGTERM-killed at when nothing else raises it; a package's ``tool_config.yaml``
    overrides it per tool (see ``auto_research.sandbox.registry``).
    """
    try:
        return int(_orch_config().get("sandbox_call_timeout_s", 300))
    except (TypeError, ValueError):
        return 300


def human_environments(config: dict | None = None) -> "dict[str, Environment]":
    """The human's own conda environments a toolkit definition may name as its ``base``
    (``human_envs``: name → prefix), bare: no activation, no externals. The toolkit names its base
    by name and this host supplies the prefix, as ``env_externals`` does for externals (A4). Units
    reach one only through a derived definition layered on it, read-only. Refused (``ValueError``):
    a name that is not an environment name (lowercase letters, digits, ``_``, ``-``) and a prefix
    inside the runtime's own conda folder (``agent_conda_dir()``): that holds the pipeline's builds,
    never a human's environment."""
    from auto_research.sandbox.env_build import _NAME
    from auto_research.sandbox.envs import Environment

    config = config if config is not None else _orch_config()
    declared = config.get("human_envs") or {}
    if not isinstance(declared, dict):
        raise ValueError("write human_envs as {name: conda prefix}")
    agent = agent_conda_dir().resolve()
    found = {}
    for name, prefix in declared.items():
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ValueError(f"human_envs: {name!r} is not an environment name; use lowercase letters, "
                             "digits, '_' and '-' (the name a toolkit definition gives as its base)")
        path = Path(str(prefix)).expanduser()
        if path.resolve().is_relative_to(agent):
            raise ValueError(f"human_envs.{name}: {path} lies in the runtime's conda folder {agent}, which "
                             "holds the pipeline's builds; name a conda environment of your own")
        found[name] = Environment(name=name, prefix=path, owner="human")
    return found


def default_definition(contract: "ToolkitContract | None" = None) -> "EnvDefinition":
    """A toolkit's default environment definition (``envs/<default_env>/``): ``contract``'s (a unit's
    toolkit), default the first declared toolkit's (``toolkit_contract.toolkit``)."""
    from auto_research.sandbox.env_build import read_definition
    from auto_research.toolkit_contract import toolkit

    contract = contract or toolkit()
    folder = contract.root / "envs" / contract.default_env
    try:
        return read_definition(folder)
    except ValueError as exc:
        raise ValueError(f"toolkit {contract.name}: {folder / 'env.yaml'} cannot be read: "
                         f"{_problems_text(exc)}") from None


def analysis_environment(config: dict | None = None, contract: "ToolkitContract | None" = None) -> "Environment":
    """A toolkit's default environment as one object: what a unit's own REPL and shell run in, the
    coder's shell starts in, and a package naming no environment runs and is tested in (toolkit
    contract ``default_env``). Resolved through :func:`env_build.build`: a derived definition (a
    human ``base``) builds nothing — its activation and boot file are copied into the runtime's own
    folder and recorded; a built one reuses its verified prefix, or builds it as the launch
    reconcile would. Raises when the definition is missing or invalid. Its activation is
    pipeline-owned: sourced only by the process that runs in it (``envs.in_environment``).
    ``config`` supplies the host's facts (``human_envs``, ``env_externals``); the definition comes
    from ``contract`` (a unit's toolkit), default the first declared toolkit's (:func:`default_definition`)."""
    from auto_research.sandbox.env_build import build

    config = config if config is not None else _orch_config()
    definition = default_definition(contract)
    return build(definition, conda_dir=agent_conda_dir(),
                 conda_exe="" if definition.base else conda_executable(),
                 base_envs=human_environments(config), externals=declared_externals(config))


def _problems_text(exc: ValueError) -> str:
    """A definition reader's refusal as one sentence (it raises with a list of problems)."""
    problems = exc.args[0] if exc.args else str(exc)
    return "; ".join(map(str, problems)) if isinstance(problems, list) else str(problems)


def check_human_envs() -> None:
    """Preflight: each declared human environment (``human_envs``) has an environment name and is a
    conda prefix with a Python outside the runtime's conda folder, every definition in each declared
    toolkit's ``envs/`` reads (a refusal names its ``env.yaml``), and every derived one names a
    declared one as its ``base``."""
    from auto_research.sandbox.env_build import read_definition
    from auto_research.toolkit_contract import toolkits

    config = _orch_config()
    try:
        humans = human_environments(config)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None
    problems = [f"human_envs.{name}: {env.prefix} is not a conda environment (no bin/python)"
                for name, env in humans.items() if not env.python.is_file()]
    folders = [folder for contract in toolkits() if (contract.root / "envs").is_dir()
               for folder in sorted((contract.root / "envs").iterdir())]
    for folder in folders:
        if not (folder / "env.yaml").is_file():
            continue
        try:
            base = read_definition(folder).base
        except ValueError as exc:
            problems.append(f"{folder / 'env.yaml'}: {_problems_text(exc)}")
            continue
        if base and base not in humans:
            problems.append(f"envs/{folder.name} layers on the human environment {base!r}, which human_envs "
                            f"does not declare (declared: {sorted(humans)}); add {base}: <conda prefix>")
    if problems:
        raise RuntimeError("; ".join(problems))


def declared_externals(config: dict | None = None) -> "dict[str, External]":
    """The software outside conda the human declares (``env_externals``), by name."""
    from auto_research.sandbox.envs import External

    config = config if config is not None else _orch_config()
    return {
        str(name): External(name=str(name), root=Path(str(spec.get("root", ""))).expanduser(),
                            stamps=tuple(str(s) for s in (spec.get("stamps") or ())))
        for name, spec in (config.get("env_externals") or {}).items()
    }


#: Names a private variable cannot take: the declaration's own carrier, the launcher's
#: (``envs.in_environment`` passes ``AR_SHELL_<VAR>`` beside ``AR_SHELL_PWD``/``AR_SHELL_MARK``) and
#: what every process start sets itself.
_RESERVED_PRIVATE = frozenset({"AR_PRIVATE_FOLDERS", "PWD", "MARK", "HOME", "PATH", "TMPDIR"})


def private_variables(config: dict | None = None) -> dict[str, str]:
    """``{variable: separator}``: the variables the declared externals give every process and call
    a folder of its own (``env_externals.<name>.private``, D19), applied by
    ``runner.private_folders``. A value is ``<folder><separator><kept>``; the folder is replaced.
    Refused: an entry that is not a variable name and a non-empty separator, a reserved name, and a
    variable declared twice (also up to case: each gets the folder ``<variable lower-cased>``)."""
    import re

    config = config if config is not None else _orch_config()
    externals = config.get("env_externals") or {}
    shape = "write env_externals as {name: {root, stamps, private: {VARIABLE: separator}}}"
    if not isinstance(externals, dict):
        raise ValueError(shape)
    found: dict[str, str] = {}
    owners: dict[str, str] = {}
    for name, spec in externals.items():
        private = (spec or {}).get("private") if isinstance(spec or {}, dict) else spec
        if not isinstance(private or {}, dict):
            raise ValueError(f"env_externals.{name}: {shape}")
        for var, sep in (private or {}).items():
            var = str(var)
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", var) or not isinstance(sep, str) or not sep:
                raise ValueError(f"env_externals.{name}.private: write each entry as VARIABLE: separator, "
                                 f"e.g. {{VAR: ';'}}; got {var!r}: {sep!r}")
            if var in _RESERVED_PRIVATE:
                raise ValueError(f"env_externals.{name}.private: {var} is reserved for the launcher; "
                                 f"name the variable the external's tools read")
            if var.lower() in owners:
                raise ValueError(f"env_externals.{name}.private: {var} is already declared on "
                                 f"{owners[var.lower()]}; declare each variable once, on one external")
            owners[var.lower()] = name
            found[var] = sep
    return found


def env_catalogue(config: dict | None = None, contract: "ToolkitContract | None" = None) -> "list[Environment]":
    """Every environment a unit may list and use: each the coding pipeline has built or derived
    (``agent_conda_dir()``; the default one among them once :func:`analysis_environment` resolved it),
    externals resolved from the human's ``env_externals`` and bases from ``human_envs``; a build of
    another definition than the toolkit's ``envs/`` holds now is marked ``superseded`` (D3c). The
    toolkit is ``contract`` (a unit's), default the first declared; an environment another
    declared toolkit defines is that toolkit's units', so it is left out."""
    from auto_research.sandbox.env_build import built_environments
    from auto_research.toolkit_contract import environment_names, toolkit, toolkits

    config = config if config is not None else _orch_config()
    contract = contract or toolkit()
    others = {f"ar-{name}" for other in toolkits() if other.name != contract.name
              for name in environment_names(other)} - {f"ar-{name}" for name in environment_names(contract)}
    return [env for env in built_environments(agent_conda_dir(), declared_externals(config),
                                              human_environments(config), definitions=contract.root / "envs")
            if env.name not in others]


def host_environment() -> "Environment":
    """The orchestrator's own environment: where in-process tools (harness tools, the lead's
    in-process toolkit calls) run. No activation, no externals."""
    import sys

    from auto_research.sandbox.envs import Environment

    return Environment(name=Path(sys.prefix).name, prefix=Path(sys.prefix), owner="human")


def env_lock_dir() -> Path:
    """Where environment locks live: under the runtime dir, outside every agent's reach."""
    return runtime_data_dir() / "conda" / "locks"


def agent_conda_dir() -> Path:
    """Where pipeline-built environments live (``envs/``), with their build records (``built/``)
    and staging: under the runtime dir, apart from the human's own envs and package cache."""
    return runtime_data_dir() / "conda"


def conda_executable() -> str:
    """The conda binary the runtime builds with: config ``conda_exe``, else ``$CONDA_EXE``, else
    the one on PATH."""
    import shutil

    configured = _orch_config().get("conda_exe") or os.environ.get("CONDA_EXE") or shutil.which("conda")
    if not configured:
        raise RuntimeError("no conda executable: set conda_exe in orchestration.yaml or CONDA_EXE")
    return str(configured)


def replay_environment(fingerprint: str, *, runner: Any = None) -> dict:
    """Rebuild the environment state a receipt stamps (its ``env`` fingerprint) from the lock store,
    into a prefix of its own under ``agent_conda_dir()/replay/`` (env plan B4), jailed. The report (:func:`sandbox.env_build.replay`) adds each recorded external's state now
    (``same``, ``changed``, ``undeclared``: an external cannot be rebuilt) and writes the recorded
    activation and boot file beside the prefix (``<prefix>.activate.sh`` / ``.boot.py``); ``owner``
    says whose they are (a pipeline environment's are coder-written: source them in a jail). A lock
    that does not hash to the fingerprint it is filed under is refused."""
    import json
    import re
    import subprocess

    from auto_research.sandbox.env_build import replay
    from auto_research.sandbox.envs import _external_stamp

    if not re.fullmatch(r"[0-9a-f]{64}", fingerprint or ""):
        raise ValueError("give the full 64-character fingerprint a receipt stamps")
    path = env_lock_dir() / f"{fingerprint}.json"
    if not path.is_file():
        raise FileNotFoundError(f"no lock for {fingerprint[:12]} in {env_lock_dir()}")
    import hashlib

    lock = json.loads(path.read_text(encoding="utf-8"))
    components = lock.get("components") if isinstance(lock, dict) else None
    if (not isinstance(components, dict) or lock.get("fingerprint") != fingerprint
            or hashlib.sha256(json.dumps(components, sort_keys=True).encode("utf-8")).hexdigest() != fingerprint):
        raise ValueError(f"the lock filed under {fingerprint[:12]} does not hash to it; it is not that state")
    report = replay(lock, conda_dir=agent_conda_dir(), conda_exe=conda_executable(),
                    runner=runner or subprocess.run)
    current = declared_externals()
    report["externals"] = {
        name: ("undeclared" if name not in current else
               "same" if _external_stamp(current[name]) == recorded else "changed")
        for name, recorded in (lock.get("externals") or {}).items()
    }
    report["owner"] = lock.get("owner")  # "pipeline": the activation is coder-written; source it jailed
    for key, suffix in (("activation_script", ".activate.sh"), ("boot_file", ".boot.py")):
        if isinstance(lock.get(key), str):
            target = Path(report["prefix"] + suffix)
            target.write_text(lock[key], encoding="utf-8")
            report[key] = str(target)
    return report

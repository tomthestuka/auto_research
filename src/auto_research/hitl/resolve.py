"""Handler resolution + the preflight channel check (CLAUDE.md §9.8, step-5 plan #4/#5).

``resolve_handler`` is the single place "am I a CLI or a library?" is decided; it picks a
concrete ``HumanHandler`` by precedence (explicit handler → explicit channel → auto-detect).
``make_human_channel_check`` is the launch-time ping registered into the preflight: it flags
green only when the resolved channel actually replies.

This module stays independent of ``auto_research.graph`` (it reads orchestration.yaml
directly) so the preflight can import it without pulling the graph stack.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any


from auto_research.config_paths import load_yaml, orchestration_yaml
from auto_research.hitl.base import HumanHandler, resolve_human
from auto_research.schemas import HumanQuery


@lru_cache(maxsize=4)
def _load_orchestration(path: Path) -> dict:
    try:
        with path.open("r", encoding="utf-8") as f:
            return load_yaml(f) or {}
    except OSError:
        return {}


def _orchestration_config() -> dict:
    """Load and cache the configured ``orchestration.yaml`` (best-effort).

    Cached **on the resolved path** rather than on nothing: an override is a per-process decision
    set before the process starts, so in a real run the key never changes, but keying on it means a
    test that points the process elsewhere is not served the previous directory's answer.
    """
    return _load_orchestration(orchestration_yaml())


@dataclass(frozen=True)
class ChannelEntry:
    """One human channel of :data:`CHANNELS`: ``handler`` its ``(module, attribute)``, a class built per run
    (with no arguments: it reads ``env_vars`` itself) or a function used as it is, ``None`` for ``none``
    (nobody attends); ``env_vars`` the environment variables its connector reads (names only); ``detached``
    whether a detached run (``graph.detached``, the agent map's launch) may be attended on it."""

    handler: tuple[str, str] | None
    env_vars: tuple[str, ...] = ()
    detached: bool = True


#: The human channels by name (step 6b row T1): the one table read by :func:`build_human_handler`, the CLI's
#: ``--human`` choices, ``run_access`` and the launch check (:func:`channel_problem`). Each connector's
#: ``ENV_VARS`` is its entry's tuple, the same object. ``run.start`` records a run's handler by its class
#: name (``human_channel``); :func:`channel_named` maps a recorded value back to its name.
CHANNELS: Mapping[str, ChannelEntry] = MappingProxyType({
    "ui": ChannelEntry(("auto_research.hitl.edge", "HumanEdge")),
    "none": ChannelEntry(None),
    "cli": ChannelEntry(("auto_research.hitl.cli", "cli_stdin_handler"), detached=False),
    "telegram": ChannelEntry(("auto_research.hitl.telegram", "TelegramHandler"),
                             ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")),
    "slack": ChannelEntry(("auto_research.hitl.slack", "SlackHandler"),
                          ("SLACK_HUMAN_CHANNEL", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN")),
    "whatsapp": ChannelEntry(("auto_research.hitl.whatsapp", "WhatsAppHandler"),
                             ("TWILIO_WHATSAPP_FROM", "WHATSAPP_TO", "TWILIO_ACCOUNT_SID", "TWILIO_API_KEY_SID",
                              "TWILIO_API_KEY_SECRET")),
})


def channel_target(name: str) -> Any:
    """The class or function channel ``name``'s entry names (imported), or ``None`` for ``none``."""
    entry = CHANNELS[name]
    if entry.handler is None:
        return None
    module, attribute = entry.handler
    return getattr(importlib.import_module(module), attribute)


def _identity(handler: Any) -> tuple[str, str] | None:
    """``(module, attribute)`` of ``handler``: the connector a stand-in declares it stands in for
    (``stands_in_for``, a dotted path), a function's own, else its class's."""
    standing = getattr(type(handler), "stands_in_for", None)
    if isinstance(standing, str) and "." in standing:
        module, _, attribute = standing.rpartition(".")
        return module, attribute
    if inspect.isfunction(handler) or inspect.ismethod(handler):
        return handler.__module__, handler.__name__
    return type(handler).__module__, type(handler).__qualname__


def channel_of(handler: Any) -> str | None:
    """The table's name of the channel ``handler`` is (an instance of a connector, the terminal's function,
    or a stand-in naming one by ``stands_in_for``), or ``None`` for a handler the table does not hold."""
    if handler is None:
        return "none"
    identity = _identity(handler)
    return next((name for name, entry in CHANNELS.items() if entry.handler == identity), None)


def channel_named(recorded: str | None) -> str | None:
    """The table's name for a channel as ``run.start`` records it (``human_channel``: a handler's class name,
    ``ui`` for a UI-only run) or as a name; ``None`` when the table holds neither."""
    if recorded is None:
        return None
    if recorded in CHANNELS:
        return recorded
    return next((name for name, entry in CHANNELS.items()
                 if entry.handler is not None and entry.handler[1] == recorded), None)


def channel_problem(channel: Any) -> str | None:
    """Why a detached launch cannot be attended on ``channel`` (the launch check's ``/channel``), or ``None``:
    a name the table does not hold (``auto`` included: a detached run has no terminal to detect), a channel
    the table marks not ``detached``, or one whose variables are unset where the launch reads them
    (``env.env_names_set``; the message names the variables, never a value)."""
    from auto_research.env import env_names_set

    names = ", ".join(CHANNELS)
    if not isinstance(channel, str) or channel not in CHANNELS:
        return f"{channel!r} is not a human channel a launch can name; name one of {names}"
    entry = CHANNELS[channel]
    if not entry.detached:
        return f"a detached run cannot be attended on {channel}: it has no terminal"
    present = env_names_set(entry.env_vars)
    unset = [var for var in entry.env_vars if var not in present]
    if unset:
        return f"the {channel} channel needs {', '.join(unset)} set (in the environment or .env)"
    return None


def build_human_handler(name: str, **cfg: Any) -> HumanHandler | None:
    """Construct the handler of channel ``name`` (:data:`CHANNELS`): its class built with ``cfg``, or its
    function as it is (the terminal's). Each connector reads its credentials from the environment; a
    selected connector with missing keys raises a clear error. ``none`` returns ``None`` (headless);
    ``ui`` a :class:`~auto_research.hitl.edge.HumanEdge` with no channel (answers come from the agent map).
    """
    key = (name or "none").lower()
    if key not in CHANNELS:
        raise ValueError(f"unknown human channel {name!r}; expected {'|'.join(CHANNELS)}")
    target = channel_target(key)
    if target is None:
        return None
    return target(**cfg) if isinstance(target, type) else target


def resolve_handler(
    human_handler: HumanHandler | None, human_channel: str | None
) -> HumanHandler | None:
    """Resolve the effective ``HumanHandler`` (decision #4).

    Precedence: an explicit ``human_handler`` wins; else an explicit ``human_channel``; else
    **auto** — an interactive stdin (``isatty``) resolves to the CLI handler, otherwise
    (library/notebook/server) the ``human_channel`` default from ``orchestration.yaml`` (or
    ``none``). Every attended handler is wrapped in one :class:`~auto_research.hitl.edge.HumanEdge`
    (an edge is kept as it is), so the UI can answer beside the channel (step 6b row H); ``None``
    stays ``None`` (nobody attends).
    """
    from auto_research.hitl.edge import HumanEdge

    if human_handler is None:
        channel = (human_channel or "auto").lower()
        if channel == "auto":
            if _stdin_is_interactive():
                channel = "cli"
            else:
                channel = str(_orchestration_config().get("human_channel", "none"))
        human_handler = build_human_handler(channel)
    if human_handler is None or isinstance(human_handler, HumanEdge):
        return human_handler
    return HumanEdge(human_handler)


def _stdin_is_interactive() -> bool:
    stdin = getattr(sys, "stdin", None)
    try:
        return bool(stdin is not None and stdin.isatty())
    except (ValueError, OSError):
        return False


def ping_timeout_s() -> float:
    """Preflight channel-ping timeout (``orchestration.yaml: human_channel_ping_timeout_s``)."""
    return float(_orchestration_config().get("human_channel_ping_timeout_s", 300))


def response_timeout_s() -> float:
    """How long a blocked role waits for a human reply before failing, shared by every HITL
    channel (``orchestration.yaml: human_response_timeout_s``, default 3600s = 1h).

    A suspend is in-process blocking (§9.8), so this caps how long the run holds the process
    waiting on a person. Default 1h is a humane response window; it is deliberately *not* tied
    to the LLM prompt-cache TTL — the default cache (5 min on Anthropic, 5-10 min on OpenAI) is
    far too short to govern a human deadline, and exceeding it only costs one cheap cold prefix
    re-prefill on resume, not a re-run.
    """
    return float(_orchestration_config().get("human_response_timeout_s", 3600))


def make_human_channel_check(
    handler: HumanHandler, *, timeout_s: float | None = None
) -> Callable[[], Awaitable[str | None]]:
    """Build the launch-time preflight check that the human channel round-trips (#5).

    Returns an async zero-arg check that pings ``handler`` and **passes only when a non-empty
    reply comes back** within ``timeout_s``; raises otherwise so the launch fails before any
    model spend. Registered by the preflight only when a handler is resolved (non-headless).

    The ping proves the remote channel (the user's ruling, row LV6b-P of ui_e2e; row T4, main's ruling 1):
    through a human edge it pings the edge's channel, so a channel error fails the launch at once, naming it.
    The UI may see the ping but never answers it: on an edge with a channel the ping is also written on the
    run's ledger as a seat's question is (``channel.message`` to ``human`` from :data:`~auto_research.hitl.
    router.PREFLIGHT`, after the channel took the ask) and closed by the line that closes one (``channel.reply``
    with the channel's source, ``channel.reply.timeout`` at the window, ``channel.reply.error`` otherwise, a
    cancelled launch included), and the edge refuses a UI answer for it; a ping a killed launch of the run
    left open is closed by :func:`close_killed_pings` at the next launch's start. On ``ui`` alone (an edge
    with no channel) there is no remote channel to prove: nothing is asked or written, and the check returns
    its note, "not applicable". Not run once an earlier check failed (:attr:`check.not_run_after_failure`, main's #9).
    """
    from auto_research.hitl.edge import HumanEdge

    limit = timeout_s if timeout_s is not None else ping_timeout_s()
    edge = handler if isinstance(handler, HumanEdge) else None
    if edge is not None and edge.inner is None:
        async def not_applicable() -> str:
            return "not applicable: the run is attended on the UI alone, so there is no remote channel to prove"

        return not_applicable
    channel = edge.inner if edge is not None else handler

    async def check() -> None:
        from auto_research.hitl.router import PREFLIGHT, question_line, reply_line

        query = HumanQuery(
            kind="blocked",
            asked_by=PREFLIGHT,
            message="Reply to confirm this run's human-response channel is live.",
        )
        # The connector's own start-up (Telegram: getMe, deleteWebhook, setMyCommands) runs before
        # the window, so the window measures only the human's reply, and a slow or failing start
        # says so itself (D2 ruling).
        start = getattr(channel, "start", None)
        if callable(start):
            try:
                started = start()
                if inspect.isawaitable(started):
                    await started
            except Exception as exc:  # noqa: BLE001 — named as the channel's start, not the human
                closer = getattr(channel, "aclose", None)
                if callable(closer):  # what the failed start opened is closed here (D1b)
                    try:
                        closed = closer()
                        if inspect.isawaitable(closed):
                            await closed
                    except Exception:  # noqa: BLE001 — the start's failure is the news
                        pass
                raise RuntimeError(
                    f"the human-response channel did not start: {type(exc).__name__}: {exc} "
                    "(or set human_channel='none' for a headless run, 'cli' for an attended "
                    "terminal)."
                ) from exc
        print(
            f"⏳ Launch preflight: a confirmation ping is going to your human channel — "
            f"reply to it to start the run (waiting up to {limit:.0f}s).",
            flush=True,
        )
        ledger = edge.monitor if edge is not None else None
        # The line that closes the recorded ping: the launch's own stop unless an outcome below replaces it.
        closing: tuple[str, int, dict] = ("channel.reply.error", 2, {"error": "the launch stopped before a reply"})
        if edge is not None:
            edge.pinging(query.id, True)
        asked = asyncio.ensure_future(resolve_human(channel, query))
        try:
            if ledger is not None:  # after the ask, as a seat's question is (hitl.router)
                await _record_ping(ledger, "channel.message", level=3, data=question_line(query),
                                   summary=f"preflight → human: {query.headline}")
            response = await asyncio.wait_for(asked, timeout=limit)
            closing = ("channel.reply", 3, reply_line(query.id, response.model_copy(
                update={"source": response.source or channel_of(channel)})))
        except TimeoutError as exc:
            closing = ("channel.reply.timeout", 3, {})
            raise RuntimeError(
                f"the human-response channel did not reply within {limit:.0f}s. Confirm the "
                "channel is reachable and someone replies to the launch ping; or set "
                "human_channel='none' (headless) to skip the channel."
            ) from exc
        except Exception as exc:  # noqa: BLE001 — keep the connector's directive, add an escape hatch
            closing = ("channel.reply.error", 2, {"error": repr(exc)})
            raise RuntimeError(
                f"the human-response channel ping failed: {exc} "
                "(or set human_channel='none' for a headless run, 'cli' for an attended terminal)."
            ) from exc
        finally:
            if not asked.done():
                asked.cancel()
            if edge is not None:
                edge.pinging(query.id, False)
            if ledger is not None:
                event, level, data = closing
                await _record_ping(ledger, event, level=level, summary=_CLOSED_SUMMARY[event],
                                   data={"query_id": query.id, **data})
        if not response.answer.strip():
            raise RuntimeError(
                "the human-response channel returned an empty reply; reply with any text to "
                "confirm it is live, or set human_channel='none' to skip the channel."
            )

    check.not_run_after_failure = "not sent"  # type: ignore[attr-defined]
    return check


#: The summary of each line that closes the launch ping on the ledger.
_CLOSED_SUMMARY = {
    "channel.reply": "human → preflight: the launch ping answered on the channel",
    "channel.reply.timeout": "no human reply to the launch ping within its window",
    "channel.reply.error": "the launch ping closed without a reply",
}


async def close_killed_pings(monitor: Any) -> list[str]:
    """Close every launch ping the run's ledger holds open (a launch killed while its ping waited) with
    ``channel.reply.unanswered``; the ids closed. Called once at the start of every launch and resume, whatever
    the channel, before the preflight (``graph.runtime``; main's ruling on review 2 #2 of row LV6b-P), so the
    page holds no question for ever and a resume tells no unit of one."""
    stale = _open_pings(monitor)
    for query_id in stale:
        await _record_ping(monitor, "channel.reply.unanswered", level=3, data={"query_id": query_id},
                           summary="an earlier launch's ping closed unanswered: its process ended")
    return stale


def _open_pings(monitor: Any) -> list[str]:
    """The ids of the launch pings the run's ledger holds open (``hitl.router.open_queries``, asked by
    ``preflight``): a launch killed while its ping waited; none for a monitor writing no ledger file."""
    from auto_research.hitl.router import PREFLIGHT, open_queries
    from auto_research.monitor.events import read_rows

    path = getattr(monitor, "jsonl_path", None)
    if path is None or not Path(path).is_file():
        return []
    return [query.query_id for query in open_queries(read_rows(path)) if query.asked_by == PREFLIGHT]


async def _record_ping(monitor: Any, event: str, *, level: int, summary: str, data: dict) -> None:
    """One line of the launch ping on the run's ledger, actor ``preflight`` (its asker); shielded, so a
    cancelled launch still closes the question it opened."""
    from auto_research.hitl.router import PREFLIGHT

    await asyncio.shield(monitor.record("channel", event, level=level, actor=PREFLIGHT,
                                        summary=summary, data=data))

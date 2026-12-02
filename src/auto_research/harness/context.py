"""Context management: the bounds of a long conversation (Phase 3 step 1, B5; class-based compaction
B5b, user rulings 2026-11-19; the record layout B5c, user rulings 2026-11-20).

**One compaction mechanism, ours, for every seat and every vendor** (provider server compaction is
off). A compaction replaces ALL rounds, the most recent included, with one user message, the record:

* a head line; **Pinned** — the session's first task and every human ruling, word for word, tagged;
* **Milestones** — one line per coding link opened and closed, rejection, ruling and report filed;
* **the conversation with the human and the team** — one time-ordered thread, word for word,
  ``[r2.1 @14:05] sender → recipient: "…"``; every text with the human whole, the last
  ``compaction_recent_team_messages`` texts with the team whole, each older one a line naming its
  receipts; texts not recognised are kept, never dropped;
* **coding links** — everything with the coding pipeline folds here: a closed link's code facts
  with the summary the lead's own fork wrote at its close; an open link written by a fork of that
  link's conversation only; the chain's state;
* **where the work stands** and **how you got here** — the fork's own words: its standing, and one
  forward-ordered paragraph whose every "because …, therefore …" cites a tag or a handle;
* **the calls** — an index: one line per call, ``[r t @time] tool → receipt`` (no arguments, no
  output: view_receipt opens each), the results the fork needs again marked to reopen with
  view_receipt; past ``compaction_index_entries`` lines the older ones fold into one count line, but
  those the fork needs or cites; the fork's **paper digests**;

then a resume line naming where the seat's reports are kept as plain text. Tags: ``r`` the pass and
round, ``t`` the model call of the turn, ``L`` the coding link, local ``@HH:MM``, the date on round
headers, ``~`` when inferred from an older ledger. The context ends on that user turn: no assistant
turn or tool call is carried, so no thinking block has to stay valid, on any model.

**The fork** is the unit's own model over its unchanged live conversation plus one instruction and
the tag index code wrote (``ContextHost.fork``: same system prompt, same tool declarations, tools
refused, the sections through the vendor's native structured output). Code checks what it returns
(every section present; every handle a receipt, every value a citation and every tag a moment of the
session, each problem marked in place, never discarded); one retry for a missing section. A fork
that raises, or a conversation already past the window, goes straight to the code-only record.

**The record's size** is capped (``compaction_record_cap_tokens``), measured in tokens at the
characters per token the unit's own last request showed (else the estimate): over the cap the fork is
asked once more for shorter sections, then older index lines fold (but those needed or cited), and a
record still over the cap raises :class:`ContextTooLarge` (the unit's recorded failure).

**When** (:class:`ContextCompaction`): forced near the window limit (window − min(max output, 20k) −
13k, Claude Code's arithmetic) or by media pressure near a provider's request ceilings; when the
cache is already cold (idle past the vendor's cache lifetime, or a key rotation) and the prompt is at
least ``compaction_cold_min_tokens``; and at a turn boundary (:func:`history_seed`; the fork reads an
earlier turn of at least that floor, a smaller one is compacted by code alone). Never a little each
round: at least one round lies between two compactions.

Guard-free: what names receipts, briefs, chain state, the ledger or the human channel comes from the
unit through :class:`ContextHost`.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from auto_research.harness.loop import Hook, LoopContext
from auto_research.models.types import (
    ModelMessage,
    ModelResponse,
    RoleModelConfig,
    ToolResultMessage,
)
from auto_research.schemas import DocumentRef, FigureRef
from auto_research.schemas.artifacts import HANDLE_PATTERN

# ── restated blocks (C4; kept for the lead's coding-span cut) ──────────────────────────────

#: Opens what code restates after a cut (the exchange with the human, the lead's chain).
RESTATED_MARK = "[Restated by the runtime as it holds them, after every cut:]"
#: Closes that block, so stripping it leaves whatever follows it in a longer text.
RESTATED_END = "[End of what the runtime restates.]"


def restated(state: str) -> str:
    """``state`` between the marks, as every cut carries it."""
    return f"{RESTATED_MARK}\n{state}\n{RESTATED_END}"


def without_restated(text: str) -> str:
    """``text`` with each restated block taken out."""
    out, rest = [], str(text)
    while RESTATED_MARK in rest:
        head, _, tail = rest.partition(RESTATED_MARK)
        out.append(head)
        rest = tail.partition(RESTATED_END)[2] if RESTATED_END in tail else ""
    return "".join(out + [rest])


# ── the replay of a recorded compaction (both shapes) ──────────────────────────────────────

#: Assistant turns the retired segment boundary kept (read only by old ledgers' parts).
KEEP_RECENT_TURNS = 4
#: Provider part types that record a tool-search discovery (OpenAI items; Anthropic blocks).
_DISCOVERY_TYPES = frozenset({"tool_search_call", "tool_search_output", "tool_search_tool_result"})
#: A segment boundary's media trigger (R3): this share of the provider's image-block limit ...
MEDIA_IMAGES_FRACTION = 0.8
#: ... or this share of its request-size limit (media bytes, base64).
MEDIA_BYTES_FRACTION = 0.7

#: The heading of a retired segment boundary's summary message, for a part recorded without one.
DEFAULT_SUMMARY_NOTE = (
    "[The middle of this turn, condensed by the runtime's summariser. It is a guide to what "
    "happened and where.]"
)


def is_discovery_turn(message: Any) -> bool:
    """Does this assistant turn carry a tool-search discovery?"""
    if not isinstance(message, ModelResponse):
        return False
    for part in message.provider_parts:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind in _DISCOVERY_TYPES:
            return True
        if kind == "server_tool_use" and str(part.get("name", "")).startswith("tool_search"):
            return True
    return False


def has_server_compaction(response: Any) -> bool:
    """Did the provider compact this call on its side (an Anthropic ``compaction`` block with a
    summary, an OpenAI ``compaction`` item)? Server compaction is off (B5b); a response carrying one
    is recorded as an anomaly by :class:`ContextBookkeeping`."""
    def done(part: Any) -> bool:
        if not isinstance(part, dict) or part.get("type") != "compaction":
            return False
        return any(isinstance(part.get(k), str) and part[k].strip()
                   for k in ("content", "encrypted_content"))

    return any(done(p) for p in getattr(response, "provider_parts", None) or ())


def summary_message(summary: str, *, note: str = DEFAULT_SUMMARY_NOTE) -> ModelMessage:
    """A retired segment boundary's summary message (old ledgers' replay)."""
    return ModelMessage(
        role="user",
        content=note + "\n" + (summary.strip() or "(the summariser returned no text)"),
    )


def apply_compaction(
    messages: Sequence[Any], part: Mapping[str, Any], *, note: str = DEFAULT_SUMMARY_NOTE
) -> list:
    """The conversation after a recorded ``compact`` rewrite, the live edit and its replay.

    ``version`` 2 (B5b): the leading system message(s) (``head``), the turn's task (``task``) and the
    compaction message (``message``, with its ``figures``, each a history figure entry). A part
    without a version is a retired segment boundary's (``head``, ``kept``, ``task``, the summary under
    ``note``, the tail from ``tail_start``), so every older ledger still replays."""
    task = part.get("task")
    head = [messages[i] for i in part.get("head") or ()]
    if part.get("version") == 2:
        return [
            *head,
            *([messages[int(task)]] if task is not None else []),
            ModelMessage(role="user", content=str(part.get("message") or ""),
                         figures=[_figure(e) for e in part.get("figures") or ()]),
        ]
    note = str(part.get("note") or note)
    return [
        *head,
        *(messages[i] for i in part.get("kept") or ()),
        *([messages[int(task)]] if task is not None else []),
        summary_message(str(part.get("summary") or ""), note=note),
        *messages[int(part["tail_start"]):],
    ]


def _figure(entry: Any) -> FigureRef:
    """A figure from a history entry (``{"ref": …, "handle": …}``) or a reference itself."""
    if isinstance(entry, FigureRef):
        return entry
    return FigureRef.model_validate(entry.get("ref", entry) if isinstance(entry, Mapping) else entry)


# ── thinking and provider context edits ────────────────────────────────────────────────────

#: Provider part types that carry a model's thinking (Anthropic blocks).
THINKING_TYPES = frozenset({"thinking", "redacted_thinking"})


def strip_thinking(messages: Sequence[Any]) -> list:
    """The conversation with every assistant turn's thinking blocks removed (ruling B6.5)."""
    out: list = []
    for message in messages:
        if isinstance(message, ModelResponse) and any(
            isinstance(p, dict) and p.get("type") in THINKING_TYPES for p in message.provider_parts
        ):
            message = message.model_copy(update={"provider_parts": [
                p for p in message.provider_parts
                if not (isinstance(p, dict) and p.get("type") in THINKING_TYPES)
            ]})
        out.append(message)
    return out


# ── the image budget at a turn boundary (B4, rulings B3/B6/B8) ─────────────────────────────

#: Image tokens a request carries at most, newest sets first (master plan B4).
IMAGE_BUDGET_TOKENS = 40_000
#: Where an eviction stops: the kept total after evicting. Below the budget so each break of the
#: cached prefix buys back about half of it (human ruling, board B8).
IMAGE_LOW_WATER_TOKENS = 20_000
#: Images a kept set holds at most, and where a count eviction stops (R7 review): small images cost
#: few tokens, so the token budget alone let a set crowd a provider's per-request image count.
IMAGE_BUDGET_COUNT = 40
IMAGE_LOW_WATER_COUNT = 20
#: Cost assumed for an image whose size cannot be read (a missing or unreadable file).
UNREADABLE_IMAGE_TOKENS = 1_600
#: The largest image a provider processes: Anthropic's high-resolution tier, "Claude 4.7 and later
#: models: max long edge 2576 px, max 4784 visual tokens"; a larger image is downscaled before it
#: is processed (platform.claude.com/docs/en/build-with-claude/vision, "Resolution and token cost").
#: The upper bound of what one image can cost, whichever vendor serves it.
MAX_LONG_EDGE = 2576
MAX_IMAGE_TOKENS = 4784


def image_tokens(path: Path | str) -> int:
    """``⌈w/28⌉·⌈h/28⌉`` for the image at ``path`` after the provider's own downscale (its header
    only is read), at most :data:`MAX_IMAGE_TOKENS`."""
    target = Path(path)
    try:
        stat = target.stat()
    except OSError:
        return UNREADABLE_IMAGE_TOKENS
    return _tokens_cached(str(target), stat.st_mtime_ns, stat.st_size)


#: How much of an image file the size read takes, growing until the decoder finds the size: an
#: image's header sits at its start (a JPEG's may follow its metadata segments).
_HEADER_READS = (1 << 16, 1 << 20, 1 << 24)


def _header_dimensions(path: str) -> tuple[int, int]:
    """``(width, height)`` from the start of the file, ``(0, 0)`` when no read finds them."""
    from auto_research.models.providers._media import _dimensions

    data = b""
    with open(path, "rb") as handle:
        for limit in _HEADER_READS:
            data += handle.read(limit - len(data))
            width, height = _dimensions(data)
            if width and height:
                return width, height
            if len(data) < limit:  # the whole file was read
                break
    return 0, 0


@lru_cache(maxsize=4096)
def _tokens_cached(path: str, mtime_ns: int, size: int) -> int:
    try:
        width, height = _header_dimensions(path)
    except Exception:  # noqa: BLE001 — an unreadable figure is costed, never fatal (no decoder,
        return UNREADABLE_IMAGE_TOKENS  # no memory, no file)
    if not (width and height):  # the decoder's answer for an image it cannot read
        return UNREADABLE_IMAGE_TOKENS
    scale = min(1.0, MAX_LONG_EDGE / max(width, height, 1))
    width, height = max(1, int(width * scale)), max(1, int(height * scale))
    return min(MAX_IMAGE_TOKENS, math.ceil(width / 28) * math.ceil(height / 28))


def _cost(figures: Sequence[FigureRef]) -> int:
    return sum(image_tokens(f.path) for f in figures)


def keep_newest(sets: Sequence[Sequence[FigureRef]]) -> list[FigureRef]:
    """At a turn boundary (ruling B6.3): the figures of the newest sets the next turn carries.

    All of them while they fit :data:`IMAGE_BUDGET_TOKENS`; past it, the oldest sets go until the
    rest fit :data:`IMAGE_LOW_WATER_TOKENS` (ruling B8). Sets are kept or dropped whole; the same
    with :data:`IMAGE_BUDGET_COUNT` / :data:`IMAGE_LOW_WATER_COUNT` images.
    """
    costs = [_cost(figs) for figs in sets]
    total = sum(costs)
    count = sum(len(figs) for figs in sets)
    start = 0
    if total > IMAGE_BUDGET_TOKENS or count > IMAGE_BUDGET_COUNT:
        while start < len(sets) and (
            total > IMAGE_LOW_WATER_TOKENS or count > IMAGE_LOW_WATER_COUNT
        ):
            total -= costs[start]
            count -= len(sets[start])
            start += 1
    return [figure for figs in sets[start:] for figure in figs]


# ── media pressure (R3) and the token estimate ─────────────────────────────────────────────

#: Tokens a provider reads per PDF page (text plus the page image; Anthropic's PDF guide gives
#: 1,500-3,000 text tokens a page plus the image), for the token trigger's estimate only.
PDF_PAGE_TOKENS = 3_000


def document_tokens(document: DocumentRef) -> int:
    """A rough token cost of a document a tool opened: pages times :data:`PDF_PAGE_TOKENS` for a
    PDF, characters / 3.5 for text; an unreadable file counts nothing."""
    try:
        data = Path(document.path).read_bytes()
    except OSError:
        return 0
    if document.mime_type == "application/pdf":
        from auto_research.models.providers._media import _pdf_page_count

        pages = _pdf_page_count(data)  # 0 when unparseable: then a byte-based guess
        return pages * PDF_PAGE_TOKENS if pages else len(data) // 4
    return int(len(data) / 3.5)


def media_trigger(
    member: RoleModelConfig, messages: Sequence[Any], kept: Sequence[Any] = ()
) -> str | None:
    """``"media"`` when the conversation's images or media bytes near the provider's documented
    per-request ceilings (R3, ``MEDIA_*_FRACTION``) and a cut would bring them back under: what the
    cut keeps (``kept``: the task and the latest round) is below the line, so a boundary never
    fires again on media it cannot remove. Else ``None``."""
    from auto_research.models.providers import media_capability, media_limits
    from auto_research.models.providers._media import media_load

    limits = media_limits(member)
    if limits is None or not (limits.max_images or limits.max_request_bytes):
        return None
    # A document sent as its local parse carries none of its bytes to the provider (Z1f), and a
    # member that takes no images is sent none (Z1h review): only what reaches the provider counts.
    capability = media_capability(member)
    images, size = media_load(messages, documents=capability.native_documents,
                              images=capability.images)
    kept_images, kept_size = media_load(kept, documents=capability.native_documents,
                                        images=capability.images)
    image_line = MEDIA_IMAGES_FRACTION * limits.max_images
    byte_line = MEDIA_BYTES_FRACTION * limits.max_request_bytes
    over_images = limits.max_images and images >= image_line
    over_bytes = limits.max_request_bytes and size >= byte_line
    if not (over_images or over_bytes):
        return None
    if (limits.max_images and kept_images >= image_line) or (
        limits.max_request_bytes and kept_size >= byte_line
    ):
        return None
    return "media"



# ── the session the context hooks read ─────────────────────────────────────────────────────


def open_session(messages: Sequence[Any], session: dict[str, Any] | None = None) -> dict[str, Any]:
    """``session`` (a new dict when ``None``) ready for the context hooks at a turn's start: where
    the turn's task is (``task_index``: its last user message), the last prompt size
    (``prompt_tokens``), the calls since the last compaction (``since``) and how much of the
    conversation the model has seen (``sent_len``). Keys already set are kept (a resumed turn
    continues its session), bar ``sent_len``. A hook that finds the session unopened opens it."""
    session = session if session is not None else {}
    session.setdefault("task_index", next(
        (i for i in range(len(messages) - 1, -1, -1)
         if isinstance(messages[i], ModelMessage) and messages[i].role == "user"),
        None,
    ))
    session.setdefault("prompt_tokens", 0)
    session.setdefault("since", 0)
    session["sent_len"] = len(messages)
    return session


def _opened(ctx: LoopContext) -> dict[str, Any]:
    """The loop's session, opened on first use (a unit that did not call :func:`open_session`)."""
    if "since" not in ctx.session:
        open_session(ctx.messages, ctx.session)
    return ctx.session


# ── the unit's side ─────────────────────────────────────────────────────────────────────────


def _no_label(part: Any) -> str | None:
    return None


def _nothing() -> Any:
    return None


def _no_problems(sections: Mapping[str, Any]) -> tuple[Mapping[str, Any], list[str]]:
    return sections, []


def _other(message: Any) -> str:
    return "other"


def _whole_text(message: Any) -> list[tuple[str, str]]:
    return [("text", str(getattr(message, "content", "") or ""))]


def _empty() -> list:
    return []


@dataclass(frozen=True)
class ContextHost:
    """What the unit supplies to the context functions.

    ``label`` names the ledger lines (``<label>.<action>.<kind>``, ``<label>.history.<kind>``);
    ``record(event, *, level, summary, data=None)`` writes one; ``member()`` is the unit's model
    member (a ``RoleModelConfig``, else context management is off); ``window(member)`` its input
    limit in tokens and ``max_output(member)`` its output limit; ``encode(message)`` a message's
    ledger form (the size estimate reads it); ``part(kind, *, turn, **extra)`` the data entry marking
    a ledger line as part of a turn's history (``figures`` / ``documents`` given as references).

    The compaction's unit side (B5b; the record layout B5c):

    * ``fork(messages, definitions, feedback, guide)`` calls the unit's own model over ``messages``
      with the compaction instruction appended and then ``guide`` (the tag index code wrote) and
      ``feedback`` (a previous answer's problems), ``definitions`` declared and refused, the
      sections through native structured output; returns the ``ModelResponse`` (``None``: no fork,
      every compaction is code-only). ``check(sections) -> (sections, notes)`` marks its handle and
      value problems in place, never discarding (ruling 2026-11-20).
    * ``link_fork(messages, definitions, link)`` — where an open coding link stands, written by a
      fork of that link's conversation only (``None``: no fork); ``links()`` every coding link of
      the session, closed and open (``link``, ``round``, ``brief_id``, ``tool``, ``status``,
      ``opened``, ``closed``, ``commit_sha``, ``reason``, ``submissions_used``,
      ``submission_cap``, ``gate``, ``review``, ``events``, ``inferred``); ``chain()`` the chain's state lines as the runtime holds them.
    * ``timeline()`` the seat's moments from its ledger (:class:`Timeline`; ``None``: untagged);
      ``exchange()`` its exchange with the human (``("to"|"from", text)``), so every human text
      is pinned; ``copies()`` the folder holding its reports' plain-text copies.
    * ``classify(message)`` what a user message is — ``human``, ``peer``, ``runtime``, ``earlier``
      (an earlier-turn record or an old summary) or ``other`` (the task, or a text not
      recognised, which is kept); ``speaker(message)`` the sender and words of a human's or a
      member's text; ``earlier_parts(message)`` an earlier record split by class (``task``,
      ``peer``, ``human``, ``text``, ``runtime``, ``wrote``, ``result``, ``summary``).
    * ``result_label(part)`` a tool output's receipt handle, ``document_label(document)`` a
      document's, ``figure_label(figure)`` a figure's; ``grounds(handle)`` whether that receipt can
      back a number; ``link_tools`` the calls the coding pipeline answers (folded into its link's
      record); ``draft_tools`` the report tools (their drafts are the report copies);
      ``trace(event)`` receives every block the compaction handles (:class:`Seams`; ``None``, the
      default, keeps only the per-class totals); ``opened(part, call)`` the receipt a call opened
      (``view_receipt``'s), named on its index line when its output has none; ``keep_shown(text,
      name)`` writes a text the unit was shown where it reads it (``read_file``) and returns that
      path, or ``None``.
    """

    label: str
    record: Callable[..., Awaitable[None]]
    member: Callable[[], Any]
    window: Callable[[Any], int | None]
    encode: Callable[[Any], Any]
    part: Callable[..., dict[str, Any]]
    fork: Callable[[list, list, str | None, str], Awaitable[Any]] | None = None
    check: Callable[[Mapping[str, Any]], tuple[Mapping[str, Any], list[str]]] = _no_problems
    link_fork: Callable[[list, list, Mapping[str, Any]], Awaitable[str | None]] | None = None
    links: Callable[[], list[dict[str, Any]]] = _empty
    chain: Callable[[], str | None] = _nothing
    timeline: Callable[[], Timeline | None] = _nothing
    exchange: Callable[[], list[tuple[str, str]]] = _empty
    copies: Callable[[], str | None] = _nothing
    classify: Callable[[Any], str] = _other
    speaker: Callable[[Any], tuple[str, str] | None] = _no_label
    earlier_parts: Callable[[Any], list[tuple[str, str]]] = _whole_text
    result_label: Callable[[Any], str | None] = _no_label
    document_label: Callable[[Any], str | None] = _no_label
    figure_label: Callable[[Any], str | None] = _no_label
    grounds: Callable[[str], bool] = lambda handle: False
    link_tools: frozenset[str] = frozenset()
    draft_tools: frozenset[str] = frozenset()
    trace: Callable[[dict], None] | None = None
    max_output: Callable[[Any], int | None] = lambda member: None
    opened: Callable[[Any, Any], str | None] = lambda part, call: None
    keep_shown: Callable[[str, str], str | None] = lambda text, name: None


async def record_context_edits(host: ContextHost, response: Any, action: str) -> None:
    """Record what a provider did to the context on the last model call
    (``ModelResponse.context_edits``): a refused replayed thinking block (B6.5), a server
    compaction (off since B5b: recorded as an anomaly), cleared tool results."""
    edits = getattr(response, "context_edits", None)
    if not edits:
        return
    label = host.label
    for edit in [e for e in edits if e.get("type") == "thinking_dropped"]:
        # Ruling B6.5: a provider refused replayed thinking as bound to another conversation;
        # the adapter removed it from that message on and sent the request once more.
        await host.record(
            f"{label}.{action}.thinking_dropped", level=2,
            summary=(f"{label}: replayed thinking was refused as bound to another "
                     f"conversation; removed from message {edit.get('from_message')} on"),
            data={"edit": edit},
        )
    compactions = [e for e in edits if e.get("type") == "compaction"]
    if compactions:
        await host.record(
            f"{label}.{action}.server_compaction", level=2,
            summary=f"{label}: the provider compacted the turn on its side, which is switched off",
            data={"edits": compactions, "server": True},
        )
    edits = [e for e in edits if e.get("type") not in ("compaction", "thinking_dropped")]
    if not edits:
        return
    cleared_tokens = sum(int(e.get("cleared_input_tokens", 0) or 0) for e in edits)
    cleared_uses = sum(int(e.get("cleared_tool_uses", 0) or 0) for e in edits)
    await host.record(
        f"{label}.{action}.context_edit",
        level=4,
        summary=(
            f"{label} context editing cleared {cleared_uses} tool result(s) "
            f"(~{cleared_tokens} tokens)"
        ),
        data={"edits": edits},
    )


async def drop_thinking(host: ContextHost, action: str, turn_id: str, messages: list) -> None:
    """Drop thinking blocks from the conversation after a provider refused them as bound to
    another conversation (ruling B6.5), recorded as a ``rewrite`` (``op: "strip_thinking"``)."""
    messages[:] = strip_thinking(messages)
    await host.record(
        f"{host.label}.{action}.thinking_stripped", level=2,
        summary=f"{host.label}: the turn's thinking blocks were dropped after a refusal",
        data=host.part("rewrite", turn=turn_id, op="strip_thinking"),
    )


# ── tags: where a moment sits in the session (B5c) ─────────────────────────────────────────


@dataclass(frozen=True)
class Moment:
    """Where something happened: its round (``r{pass}.{round}``, ``r{pass}``, ``~`` when inferred
    from an older ledger), its local time, the model call of the seat's turn (``t``) and the coding
    link (``L``) it belongs to."""

    round: str = "r?"
    at: datetime | None = None
    turn: int | None = None
    link: int | None = None


def tag(moment: Moment | None, *, turn: bool = False, link: bool = False) -> str:
    """The one tag format: ``[r2.1 t3 @14:05]``, ``[r2 L1 @14:05]``, ``[r2 @14:05]``; a moment the
    record cannot place reads ``[~r?]``."""
    if moment is None:
        return "[~r?]"
    words = [moment.round]
    if turn and moment.turn is not None:
        words.append(f"t{moment.turn}")
    if link and moment.link is not None:
        words.append(f"L{moment.link}")
    if moment.at is not None:
        words.append(f"@{moment.at:%H:%M}")
    return "[" + " ".join(words) + "]"


#: Any tag the record writes (the check of the fork's trajectory reads them).
TAG_PATTERN = re.compile(r"\[~?r(?:\d+(?:\.\d+)?|\?)(?: t\d+)?(?: L\d+)?(?: @\d{2}:\d{2})?\]")


@dataclass
class Timeline:
    """The seat's moments, read from its ledger by the unit (``ContextHost.timeline``): each call
    by its id (the model call that made it, ``calls``; when its result came back, ``results``),
    each user text it was shown in order (``users``), each turn's start (``starts``), the coding
    links' windows (``links``: ``{"link", "round", "opened", "closed"}``) and the moment now."""

    calls: dict[str, Moment] = field(default_factory=dict)
    results: dict[str, Moment] = field(default_factory=dict)
    users: list[tuple[str, Moment]] = field(default_factory=list)
    starts: dict[str, Moment] = field(default_factory=dict)
    links: list[dict[str, Any]] = field(default_factory=list)
    now: Moment = field(default_factory=Moment)
    #: The place a turn opening now takes (a turn-boundary record's moment).
    next: Moment | None = None
    #: Every text the seat was shown from the human or a member and every text it delivered to
    #: them (``{"moment", "sender", "recipient", "words"}``), in order; ``None``: the conversation
    #: and the previous record are the thread's only source.
    texts: list[dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        self._taken: set[int] = set()

    def user(self, text: str, before: datetime | None = None) -> Moment | None:
        """The moment the seat was shown ``text``: the latest showing of these words at or before
        ``before`` (the next model call after the text) not yet taken, so a text shown twice has
        two moments and an earlier turn's showing is never taken for a later one."""
        key = " ".join(str(text).split())
        found = [(i, m) for i, (t, m) in enumerate(self.users)
                 if i not in self._taken and " ".join(t.split()) == key
                 and (before is None or m.at is None or m.at <= before)]
        if not found:
            return None
        i, moment = found[-1]
        self._taken.add(i)
        return moment

    def link_at(self, at: datetime | None) -> int | None:
        """The coding link open at ``at``, if any."""
        if at is None:
            return None
        for window in self.links:
            opened, closed = window.get("opened"), window.get("closed")
            if opened is not None and opened <= at and (closed is None or at <= closed):
                return window.get("link")
        return None


def _date(moment: Moment | None) -> str:
    return f"{moment.at:%Y-%m-%d}" if moment is not None and moment.at is not None else ""


def _round_header(moment: Moment | None) -> str:
    """A round's header line: its tag and its date (the only place a date is written)."""
    if moment is None:
        return "---- earlier, not placed ----"
    date = _date(moment)
    return f"---- {moment.round}" + (f" · {date}" if date else "") + " ----"


# ── the compaction message ──────────────────────────────────────────────────────────────────

#: The fork's text sections, each "None" when it has nothing: where the work stands (B9) ...
PROGRESS_SECTIONS = ("done", "open_items", "current_work", "next_steps")
#: ... and how it got there (B10): one forward-ordered paragraph whose every "because …,
#: therefore …" cites a tag or a handle.
REASONING_SECTIONS = ("trajectory",)
FORK_TEXT_SECTIONS = PROGRESS_SECTIONS + REASONING_SECTIONS
#: The fork's lists: receipt handles its open work needs to read again (marked on their stubs:
#: reopen with view_receipt), and one digest per paper (``{"handle", "digest"}``).
FORK_LIST_SECTIONS = ("needed", "paper_digests")
SECTION_TITLES = {"done": "Done", "open_items": "Open", "current_work": "Current work",
                  "next_steps": "Next"}

#: The first words of every compaction message (how a later compaction finds the previous one).
COMPACTION_HEAD = "[The runtime compacted your conversation"
H_PINNED = "==== Pinned: your first task and the human's rulings, word for word ===="
H_MILESTONES = "==== Milestones ===="
H_THREAD = "==== Your conversation with the human and the team, word for word ===="
#: Where an older record kept the other texts word for word (read when carried, never written).
H_OTHER = "==== Other texts you were shown, word for word ===="
#: The other texts a unit was shown (a child's report, a brief, an answer), one line each.
H_SHOWN = "==== Other texts you were shown, one line each ===="
S_BRIEFINGS = "---- Earlier briefings, word for word (no fork summarised them) ----"
H_LINKS = "==== Your coding links ===="
H_STANDS = "==== Where the work stands, in your own words ===="
H_PATH = "==== How you got here, in your own words ===="
H_CALLS = "==== Your calls ===="
H_DIGESTS = "==== Paper digests ===="
H_EARLIER = "==== Earlier summaries, as they were written ===="
_H2 = (H_PINNED, H_MILESTONES, H_THREAD, H_OTHER, H_SHOWN, H_LINKS, H_STANDS, H_PATH, H_CALLS, H_DIGESTS,
       H_EARLIER)
S_FIRST_TASK = "---- Your first task in this session ----"
S_RULINGS = "---- The human's rulings, oldest first ----"
S_CHAIN = "---- Your coding chain, as the runtime holds it ----"
_H3 = re.compile(r"^---- (.+) ----$")

RESUME_LINE = (
    "Continue your work from where it stopped: take up the current work and its next step at "
    "once, with this record as your context. Each receipt it names is the record of that result, "
    "and view_receipt opens it in full."
)
#: The line over the human's rulings (C4: the human's texts are direction, never receipts).
RULINGS_NOTE = ("The human's texts are direction for your work: follow each as the ruling it is, "
                "and back every value you report with your receipts.")
#: The fork's mark on a stub whose result its open work needs again.
NEEDED_MARK = "needed: reopen with view_receipt"
#: How an unknown tag is marked in place in the fork's trajectory (never discarded).
UNKNOWN_TAG_MARK = " [no moment of this session has this tag]"
#: A call's index line names this when no receipt holds its result.
NO_RECEIPT = "no receipt"
#: The fork's view: a tool output this short stays as it is; a longer one may be read as its stub.
STUB_KEEP_CHARS = 300
#: The fork's view: an output without a receipt keeps this much of its start in its stub.
STUB_HEAD_CHARS = 1_500
#: The fork's view: how much of a call's arguments a stub shows.
STUB_ARGS_CHARS = 300
#: The forced trigger, Claude Code's arithmetic: the window less the output reserve (the member's
#: output limit, at most this) less this margin.
OUTPUT_RESERVE_TOKENS = 20_000
FORCED_MARGIN_TOKENS = 13_000
#: Characters per token for the estimate.
CHARS_PER_TOKEN = 3.5
#: A measured characters-per-token reading counts only inside this range (current tokenizers read
#: about 2 to 4.5 characters a token); one outside it (a usage report summing several passes, a
#: prompt the provider shortened on its side, media the estimate missed) is no measurement.
MEASURED_CHARS_PER_TOKEN = (1.5, 6.0)
#: The thrash breaker: a forced compaction this many model calls or fewer after the previous one
#: counts as a refill; this many refills in a row stop cold-cache compaction for the session.
REFILL_CALLS = 3
REFILLS_TO_STOP = 3

_CITED = re.compile(r"\{\{\s*([^\s#{}\"]+)#(/[^{}\n]*?)?\s*\}\}")


class CompactionStopped(Exception):
    """A fork the unit's own caller refused before sending it (a replay's spend cap): it passes
    through the compaction as itself, never read as a failed fork."""


class ContextTooLarge(RuntimeError):
    """What code restates word for word (C5 + C4) is larger than the window by itself: the turn ends
    as a recorded failure naming the cause (a hook's exception, routed by the loop)."""


def is_compaction_message(message: Any) -> bool:
    return (isinstance(message, ModelMessage) and message.role == "user"
            and str(message.content).startswith(COMPACTION_HEAD))


def parse_compaction(text: str) -> dict[str, dict[str | None, str]]:
    """A compaction message's blocks: ``{H2 heading: {H3 heading or None: body}}``. Only the known
    headings open a block, so a verbatim text's own markdown stays inside its body."""
    out: dict[str, dict[str | None, str]] = {}
    h2: str | None = None
    h3: str | None = None
    lines: list[str] = []

    def close() -> None:
        if h2 is not None:
            body = "\n".join(lines).strip("\n")
            if body or h3 is not None:
                out.setdefault(h2, {})[h3] = body

    for line in str(text).split("\n"):
        if line in _H2:
            close()
            h2, h3, lines = line, None, []
        elif h2 is not None and _H3.match(line):
            close()
            h3, lines = line, []
        elif line.startswith(RESUME_LINE):
            close()
            h2, h3, lines = None, None, []
        else:
            lines.append(line)
    close()
    return out


def _block_text(subs: Mapping[str | None, str] | None) -> str:
    """A parsed block written back as it stood (its sub-headings and bodies, in order)."""
    out: list[str] = []
    for h3, body in (subs or {}).items():
        if h3:
            out.append(h3)
        if body:
            out.append(body)
    return "\n".join(out)


def prose(text: str) -> str:
    """A JSON payload (a task, a briefing) as prose fields: ``key: value`` lines, nested objects
    indented, lists as ``-`` items, every string word for word (no escapes), empty fields left out,
    a note after the payload kept as it is; any other text as it is."""
    stripped = str(text).strip()
    if not stripped.startswith("{"):
        return text
    try:
        value, end = json.JSONDecoder().raw_decode(stripped)
    except ValueError:
        return text
    if not isinstance(value, dict):
        return text
    after = stripped[end:].strip()  # a note the runtime wrote after the payload, as it is
    lines: list[str] = []

    def scalar(v: Any) -> str:
        return ("true" if v else "false") if isinstance(v, bool) else str(v)

    def walk(v: Any, depth: int, key: str | None) -> None:
        pad = "  " * depth
        if isinstance(v, dict):
            if key is not None:
                lines.append(f"{pad}{key}:")
            inner = depth + (1 if key is not None else 0)
            for k, x in v.items():
                if x not in (None, "", [], {}):
                    walk(x, inner, str(k))
        elif isinstance(v, list):
            lines.append(f"{pad}{key}:")
            for x in v:
                if isinstance(x, dict | list):
                    lines.append(f"{pad}  -")
                    walk(x, depth + 2, None if isinstance(x, dict) else "items")
                else:
                    lines.append(f"{pad}  - " + scalar(x).replace("\n", "\n" + pad + "    "))
        else:
            text_ = scalar(v)
            if "\n" in text_:
                lines.append(f"{pad}{key}:\n{pad}  " + text_.replace("\n", "\n" + pad + "  "))
            else:
                lines.append(f"{pad}{key}: {text_}")

    walk(value, 0, None)
    return "\n".join(lines + ([after] if after else []))


def _tokens(chars: int) -> int:
    return round(chars / CHARS_PER_TOKEN)


def _outline(content: str) -> str | None:
    """A depth-2 key outline of a JSON output, with array lengths, or ``None`` for text."""
    text = content.strip()
    if not text or text[0] not in "[{":
        return None
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return None

    def walk(v: Any, depth: int) -> str:
        if isinstance(v, dict):
            if depth == 0:
                return "{…}"
            items = []
            for k, x in v.items():
                inner = walk(x, depth - 1)
                items.append(f"{k}: {inner}" if inner else str(k))
            return "{" + ", ".join(items) + "}"
        if isinstance(v, list):
            if v and isinstance(v[0], dict | list) and depth > 0:
                return f"[{len(v)} × {walk(v[0], depth - 1)}]"
            return f"[{len(v)}]"
        return ""

    return walk(value, 2) or None


def _args(call: Any, limit: int | None = STUB_ARGS_CHARS) -> str:
    text = json.dumps(dict(getattr(call, "arguments", None) or {}), ensure_ascii=False, default=str)
    return text if limit is None or len(text) <= limit else text[:limit] + "…"


def _cited(messages: Sequence[Any]) -> dict[str, list[str]]:
    """Every ``{{handle#/pointer}}`` the unit wrote (its texts and its calls' arguments), by handle."""
    out: dict[str, list[str]] = {}
    for message in messages:
        if not isinstance(message, ModelResponse):
            continue
        texts = [message.content or ""] + [_args(c, None) for c in message.tool_calls]
        for text in texts:
            for m in _CITED.finditer(text):
                pointers = out.setdefault(m.group(1), [])
                cite = "{{" + m.group(1) + "#" + (m.group(2) or "") + "}}"
                if cite not in pointers:
                    pointers.append(cite)
    return out


def _indent(text: str) -> str:
    return str(text).replace("\n", "\n    ")


def stub(host: ContextHost, part: Any, call: Any, *, cited: Mapping[str, list[str]]) -> str:
    """One tool output as the fork reads it when the conversation is past the forced line
    (:func:`fork_view`): ``tool {arguments} → receipt · size · ok/error · keys · cited · figures ·
    papers``; whole when about one line long; its start when no receipt holds it. The record itself
    lists calls as :func:`index_entry` lines."""
    handle = host.result_label(part)
    content = str(getattr(part, "content", "") or "")
    who = (f"{handle} ({'evidence' if host.grounds(handle) else 'a record'})" if handle
           else "no receipt")
    words = [f"→ {who}", f"{len(content):,} characters", "error" if part.is_error else "ok"]
    outline = _outline(content)
    if outline:
        words.append(f"keys {outline}")
    if handle and cited.get(handle):
        words.append(f"you cited {', '.join(cited[handle])}")
    if part.figures:
        named = [host.figure_label(f) or Path(f.path).name for f in part.figures]
        words.append(f"figures {', '.join(named)} (view_receipt shows each)")
    for document in part.documents:
        paper = host.document_label(document)
        words.append(f"it opened {document.title or Path(document.path).name}"
                     + (f" ({paper})" if paper else ""))
    # A report tool's arguments are the draft: its plain-text copy holds it, so the stub names it.
    shown = ("{… the draft; your report copies hold it}" if part.name in host.draft_tools
             else _args(call))
    line = (f"- {part.name or 'tool'} {shown} " + " · ".join(words))
    if len(content) <= STUB_KEEP_CHARS and not part.figures and not part.documents:
        line += ":\n    " + _indent(content)
    elif not handle:
        line += f"; its first {STUB_HEAD_CHARS:,} characters:\n    " + _indent(content[:STUB_HEAD_CHARS])
    return line


def index_entry(host: ContextHost, part: Any, moment: Moment | None, call: Any = None) -> str:
    """One call as the record lists it (B11, user rulings 2026-12-01/02): ``- [r t @time] tool →
    receipt`` (a call whose output has none names the receipt it opened, ``view_receipt``'s; else
    ``→ no receipt``), no arguments and no output; view_receipt opens the receipt."""
    handle = host.result_label(part) or host.opened(part, call) or NO_RECEIPT
    return f"- {tag(moment, turn=True)} {part.name or 'tool'} → {handle}"


#: An index line: ``- [tag] tool → receipt`` and an optional needed mark.
_INDEX_LINE = re.compile(r"^- (" + TAG_PATTERN.pattern + r") (\S+) → (\S+(?: receipt)?)(?: · .*)?$")
#: A full stub an older record carries: its receipt or ``no receipt`` before its size.
_FULL_STUB = re.compile(r" → (no receipt|(\S+) \((?:evidence|a record)\)) · [\d,]+ characters · ")
#: An old (pre-B5c) record's index line, carried by an earlier record.
_OLD_CARRIED = re.compile(r"\[earlier output\] (\S+) returned")
#: The receipt an old record names for an output.
_VIEW_HANDLE = re.compile(r'view_receipt\("([^"]+)"\)|\[receipt ([^\]\s]+)\]')
#: The line older index lines fold into.
_COUNT_LINE = re.compile(r"^- ([\d,]+) earlier calls \(([^)]*)\): not listed; ")
#: A handle written in a text (``schemas.artifacts.HANDLE_PATTERN``).
_HANDLE_IN_TEXT = re.compile(rf"(?<![\w:\-])({HANDLE_PATTERN})(?![\w])")


def _count_line(first: str, last: str, n: int) -> str:
    """The line older index lines fold into (user ruling 2026-12-02): their count and rounds."""
    rounds = first if first == last else f"{first}–{last}"
    return f"- {n:,} earlier calls ({rounds}): not listed; the ones that matter are named in your account above"


_SHOWN_COUNT = re.compile(r"^- ([\d,]+) earlier texts you were shown \(([^)]*)\): not listed; ")
_LINKS_COUNT = re.compile(r"^- ([\d,]+) earlier coding links: not listed; ")


def _shown_count(n: int, rounds: Sequence[str]) -> str:
    span = rounds[0] if rounds[0] == rounds[-1] else f"{rounds[0]}–{rounds[-1]}"
    return (f"- {n:,} earlier texts you were shown ({span}): not listed; the words of each kept as a file "
            "stay under shown/")


def _links_count(n: int, rounds: Sequence[str]) -> str:
    return f"- {n:,} earlier coding links: not listed; the ones that matter are named in your account above"


def _fold_older(lines: Sequence[str], pattern: re.Pattern, count_line: Callable[[int, Sequence[str]], str],
                keep: int) -> list[str]:
    """``lines`` (one entry each) with every entry older than the newest ``keep`` folded into one count
    line at the top, merged with a carried one (``pattern`` reads it: its count, and its rounds)."""
    count, rounds, items = 0, [], []
    for line in lines:
        if not line.strip():
            continue
        m = pattern.match(line)
        if m:
            count += int(m.group(1).replace(",", ""))
            if m.lastindex and m.lastindex >= 2:
                rounds += m.group(2).split("–")
        else:
            items.append(line)
    folded = items[:max(0, len(items) - keep)]
    if not folded and not count:
        return items
    rounds += [_round_of(line) for line in folded]
    return [count_line(count + len(folded), rounds or ["~r?"])] + items[len(folded):]


def _round_of(line: str) -> str:
    """The round an index line's tag names (``r3`` of ``[r3 t2 @14:05]``), ``~r?`` when untagged."""
    found = TAG_PATTERN.match(line, 2)
    return found.group(0)[1:-1].split(" ", 1)[0] if found else "~r?"


def _terse_lines(text: str | None, *, keep_marks: bool) -> list[str]:
    """A carried Calls block as index lines: each entry ``- [tag] tool → receipt`` (a full stub an
    older record wrote shortened to it, its output lines dropped), round headers and the count line
    as they are; the needed mark kept only when ``keep_marks``."""
    out: list[str] = []
    for line in (text or "").split("\n"):
        if not line.strip() or line.startswith("    "):
            continue  # an older stub's output, kept by its receipt
        if not line.startswith("- ") or _COUNT_LINE.match(line):
            out.append(line)
            continue
        marked = NEEDED_MARK in line
        found = TAG_PATTERN.match(line, 2)
        label = found.group(0) if found else "[~r?]"
        rest = line[found.end():].strip() if found else line[2:]
        old = _OLD_CARRIED.search(rest)
        full = list(_FULL_STUB.finditer(rest))
        terse = _INDEX_LINE.match(line)
        if old:
            view = _VIEW_HANDLE.search(rest)
            name, handle = old.group(1), (view.group(1) or view.group(2)) if view else NO_RECEIPT
        elif full:
            name, handle = rest.split(" ", 1)[0], full[-1].group(2) or NO_RECEIPT
        elif terse:
            name, handle = terse.group(2), terse.group(3)
        else:  # an old record's call line (``tool {arguments}``): its tool, no receipt
            name, handle = (rest.split(" ", 1)[0] or "tool"), NO_RECEIPT
        out.append(f"- {label} {name} → {handle}" + (f" · {NEEDED_MARK}" if marked and keep_marks else ""))
    return out


def _bound_index(lines: Sequence[str], bound: int, keep: set[str]) -> list[str]:
    """The Calls block with every index line older than the last ``bound`` folded into one count
    line at its top (merged with a carried one), except a line marked needed or whose tag is in
    ``keep`` (the fork cites it); a round header left with no line under it goes."""
    count: tuple[str, str, int] | None = None
    items: list[str] = []
    for line in lines:
        m = _COUNT_LINE.match(line)
        if m:
            first, _, last = m.group(2).partition("–")
            count = (first, last or first, int(m.group(1).replace(",", "")))
        else:
            items.append(line)
    entries = [i for i, line in enumerate(items) if line.startswith("- ")]
    folded = [i for i in entries[:max(0, len(entries) - bound)]
              if NEEDED_MARK not in items[i]
              and (TAG_PATTERN.match(items[i], 2) or [None])[0] not in keep]
    if folded:
        rounds = [_round_of(items[i]) for i in folded]
        count = ((count[0] if count else rounds[0]), rounds[-1], (count[2] if count else 0) + len(folded))
    gone = set(folded)
    kept = [line for i, line in enumerate(items) if i not in gone]
    out = [line for k, line in enumerate(kept)
           if not _H3.match(line) or (k + 1 < len(kept) and kept[k + 1].startswith("- "))]
    return ([_count_line(*count)] if count else []) + out


#: An entry of the conversation: ``- [tag] sender → recipient: "words"``.
_THREAD_LINE = re.compile(r"^- (" + TAG_PATTERN.pattern + r") (\S+) → (\S+): ")
_FOLDED_TEXT = ": [an earlier text, folded by the runtime"


def _fold_team(text: str, keep: int) -> tuple[str, set[str]]:
    """The conversation block with every text with the team but the last ``keep`` written as one
    line (its tag, who to whom, the receipts it names); a text with the human stays whole. Returns
    the block and the folded texts' words (normalised), for the accounting."""
    items: list[list[str]] = []
    for line in text.split("\n"):
        if line.startswith("    ") and items and items[-1][0].startswith("- "):
            items[-1].append(line)
        else:
            items.append([line])
    team = []
    for k, item in enumerate(items):
        m = _THREAD_LINE.match(item[0])
        if m and "human" not in (m.group(2), m.group(3)) and _FOLDED_TEXT not in item[0]:
            team.append((k, m))
    folded: set[str] = set()
    for k, m in team[:max(0, len(team) - keep)]:
        whole = "\n".join(items[k])
        words = whole[m.end():].strip()
        if words.startswith('"') and words.endswith('"'):
            words = words[1:-1]
        folded.add(" ".join(words.split()))
        handles = list(dict.fromkeys(_HANDLE_IN_TEXT.findall(words)))
        items[k] = [f"- {m.group(1)} {m.group(2)} → {m.group(3)}{_FOLDED_TEXT}; "
                    + (f"it names {', '.join(handles)}]" if handles else "it names no receipt]")]
    return "\n".join("\n".join(item) for item in items), folded


@dataclass
class Compaction:
    """One compaction's result: the message text, the figures it carries, how it was written
    (``mode`` ``fork`` or ``code``), the fork's answers and usage, and the per-class sizes."""

    text: str
    figures: list[FigureRef]
    mode: str
    sections: Mapping[str, Any] | None
    problems: list[str]
    attempts: list[dict[str, Any]]
    after: dict[str, int]
    before: dict[str, int]
    fork_input: str = "live"
    notes: list[str] = field(default_factory=list)
    keep_task: bool = True
    task_index: int | None = None
    inventory: dict[str, Any] = field(default_factory=dict)
    guide: str = ""
    #: The record's size in tokens, as measured against its cap, and the reading it was measured at
    #: (``None``: the estimate's).
    record_tokens: int = 0
    chars_per_token: float | None = None


def _definitions_chars(definitions: Sequence[Mapping[str, Any]]) -> int:
    return len(json.dumps(list(definitions), default=str))


#: The information classes, and the row of the runtime's own texts.
CLASSES = ("c5", "c4", "c3", "c2", "c1", "runtime")
#: A block's fate in a compaction, grouped for the reconciliation.
FATE_GROUPS = {"kept verbatim": "kept", "kept verbatim (already held)": "kept",
               "restated by code": "kept", "carried verbatim": "kept",
               "stubbed by code": "transformed", "folded to one line by code": "transformed",
               "summarised by the fork": "transformed", "read by the fork (opaque)": "transformed",
               "folded into its coding link's record": "transformed",
               "superseded (a plain-text copy in the seat's folder)": "transformed",
               "dropped (runtime text)": "dropped", "dropped (no fork)": "dropped",
               "dropped (view_receipt reopens it)": "dropped"}


class Seams:
    """The compaction's accounting seam (user design 2026-11-20): the compactor reports each block
    at the moment it handles it — its class, size, fate and where it went (``block``) — and each
    block of the context it builds (``placed``). Nothing is reclassified afterwards: a block's class
    is the compactor's own decision. The per-class totals are always kept (cheap: a few additions
    per block) and recorded with the compaction event; the full trace goes to ``trace`` only when
    one is given (off in production, on for the audit and the replay)."""

    def __init__(self, trace: Callable[[dict], None] | None = None) -> None:
        self.trace = trace
        self.rows = {c: {"before": 0, "kept": 0, "transformed": 0, "dropped": 0, "after": 0}
                     for c in CLASSES}

    def block(self, cls: str, label: str, chars: float, fate: str, where: str = "") -> None:
        tokens = _tokens(int(chars))
        row = self.rows[cls]
        row["before"] += tokens
        row[FATE_GROUPS[fate]] += tokens
        if self.trace is not None:
            self.trace({"side": "before", "class": cls, "label": label, "tokens": tokens,
                        "fate": fate, "where": where})

    def placed(self, cls: str, label: str, chars: float, origin: str) -> None:
        tokens = _tokens(int(chars))
        self.rows[cls]["after"] += tokens
        if self.trace is not None:
            self.trace({"side": "after", "class": cls, "label": label, "tokens": tokens,
                        "origin": origin})

    def report(self) -> dict[str, Any]:
        return {"before": {c: r["before"] for c, r in self.rows.items()},
                "after": {c: r["after"] for c, r in self.rows.items()},
                "reconciliation": {c: dict(r) for c, r in self.rows.items()}}


#: Each record block's class, for the seam.
_RECORD_CLASS = {H_PINNED: "c4", H_MILESTONES: "c3", H_THREAD: "c4", H_OTHER: "c4", H_SHOWN: "c3",
                 H_LINKS: "c3",
                 H_STANDS: "c3", H_PATH: "c2", H_CALLS: "c1", H_DIGESTS: "c1", H_EARLIER: "c3"}


def _carried(messages: Sequence[Any]) -> dict[str, dict[str | None, str]]:
    """The blocks of the latest compaction message in ``messages`` (empty when none)."""
    for message in reversed(messages):
        if is_compaction_message(message):
            return parse_compaction(message.content)
    return {}


def _join(*parts: str | None) -> str:
    return "\n".join(p for p in parts if p and p.strip())


def _fork_sections_ok(sections: Any) -> list[str]:
    """The harness's own check of the fork's answer: every section present and a non-empty text
    ("None" when it has nothing), the lists well formed."""
    if not isinstance(sections, Mapping):
        return ["no structured answer came back; return every section of the schema"]
    problems = []
    for key in FORK_TEXT_SECTIONS:
        value = sections.get(key)
        if not isinstance(value, str) or not value.strip():
            problems.append(f"section {key} is missing or empty; write None when it has nothing")
    needed = sections.get("needed")
    if not isinstance(needed, list) or not all(isinstance(h, str) for h in needed):
        problems.append("needed must be a list of receipt handles")
    digests = sections.get("paper_digests")
    if not isinstance(digests, list) or not all(
        isinstance(d, Mapping) and isinstance(d.get("handle"), str) and isinstance(d.get("digest"), str)
        for d in digests
    ):
        problems.append("paper_digests must be a list of {handle, digest}")
    return problems


def mark_tags(text: str, known: set[str]) -> tuple[str, list[str]]:
    """``text`` with every tag no moment of the session carries marked in place, and the notes."""
    notes: list[str] = []

    def sub(m: re.Match) -> str:
        if m.group(0) in known:
            return m.group(0)
        notes.append(f"{m.group(0)} names no moment of this session (marked in place)")
        return m.group(0) + UNKNOWN_TAG_MARK

    return TAG_PATTERN.sub(sub, text), notes


def _usage(response: Any) -> dict[str, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    return {k: int(getattr(usage, k, 0) or 0) for k in
            ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens",
             "reasoning_tokens")}


def _estimate(host: ContextHost, messages: Sequence[Any]) -> int:
    """Characters / 3.5 of the encoded messages, plus each figure's and document's tokens."""
    total = sum(len(json.dumps(host.encode(m), default=str)) for m in messages) / CHARS_PER_TOKEN
    return round(total + sum(_media_tokens(m) for m in messages))


def _media_tokens(message: Any) -> int:
    """The tokens of a message's figures and documents (its tool results' included)."""
    figures = list(getattr(message, "figures", None) or ())
    documents = list(getattr(message, "documents", None) or ())
    if isinstance(message, ToolResultMessage):
        for p in message.results:
            figures += list(p.figures)
            documents += list(p.documents)
    return sum(image_tokens(f.path) for f in figures) + sum(document_tokens(d) for d in documents)


def _chars_per_token(host: ContextHost, messages: Sequence[Any],
                     definitions: Sequence[Mapping[str, Any]]) -> float | None:
    """The characters per token the unit's own latest request showed: the text of the messages
    before the latest response whose usage is a measurement (:func:`_read_text`: what the provider
    reads, never the ledger's form, whose provider parts repeat an assistant turn), with the tools
    declared resident (a deferred tool is not in the prompt), over that response's prompt tokens
    less its media's estimate. A
    response that ran a tool search (its usage sums several passes) or reads outside
    :data:`MEASURED_CHARS_PER_TOKEN` is passed over for the one before it; ``None`` without any."""
    chars, media = [0], [0.0]  # before each message: its text's characters, its media's tokens
    for m in messages:
        chars.append(chars[-1] + len(_read_text(m)))
        media.append(media[-1] + _media_tokens(m))
    tools = len(json.dumps([d for d in definitions if not d.get("defer_loading")], ensure_ascii=False,
                           default=str))
    low, high = MEASURED_CHARS_PER_TOKEN
    for i in range(len(messages) - 1, -1, -1):
        response = messages[i]
        usage = getattr(response, "usage", None) if isinstance(response, ModelResponse) else None
        prompt = (usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens) if usage else 0
        if not prompt or is_discovery_turn(response) or prompt - media[i] <= 0:
            continue
        ratio = (chars[i] + tools) / (prompt - media[i])
        if low <= ratio <= high:
            return ratio
    return None


def _read_text(message: Any) -> str:
    """The text a provider reads of one message: a message's words, a response's words and each
    call's name and arguments, each tool result's content (media counted apart)."""
    if isinstance(message, ModelResponse):
        return (message.content or "") + "".join(
            c.name + json.dumps(dict(c.arguments or {}), ensure_ascii=False, default=str)
            for c in message.tool_calls)
    if isinstance(message, ToolResultMessage):
        return "".join(str(p.content or "") for p in message.results)
    return str(getattr(message, "content", "") or "")


def _record_tokens(text: str, ratio: float | None) -> int:
    """A record's size in tokens: its text at the measured characters per token, else at the
    estimate's."""
    return math.ceil(len(text) / (ratio or CHARS_PER_TOKEN))


def _forced_line(host: ContextHost, member: Any, window: int | None) -> int | None:
    if not window:
        return None
    reserve = min(int(host.max_output(member) or OUTPUT_RESERVE_TOKENS), OUTPUT_RESERVE_TOKENS)
    return window - reserve - FORCED_MARGIN_TOKENS


def fork_view(host: ContextHost, messages: Sequence[Any], definitions: Sequence[Any],
              line: int | None) -> tuple[list, int]:
    """The conversation the fork reads: unchanged while it fits under ``line``; else each oversize
    tool output (largest first) replaced by its code stub until it fits, and every thinking block
    after the first replaced message left out (the newest run of thinking may be left out; a
    changed earlier message would invalidate it). Returns ``(messages, outputs replaced)``."""
    view = list(messages)
    if line is None or _estimate(host, view) + _tokens(_definitions_chars(definitions)) <= line:
        return view, 0
    cited = _cited(view)
    calls_of: dict[int, dict[str, Any]] = {}
    sized: list[tuple[int, int, int]] = []  # (chars, message index, part index)
    calls: dict[str, Any] = {}
    for i, message in enumerate(view):
        if isinstance(message, ModelResponse):
            calls = {c.id: c for c in message.tool_calls}
        elif isinstance(message, ToolResultMessage):
            calls_of[i] = calls
            for j, part in enumerate(message.results):
                # A paper or a figure counts at its tokens: a short text can carry a long PDF.
                size = len(part.content or "") + round(CHARS_PER_TOKEN * (
                    sum(document_tokens(d) for d in part.documents)
                    + sum(image_tokens(f.path) for f in part.figures)))
                if size > STUB_KEEP_CHARS:
                    sized.append((size, i, j))
    replaced, first = 0, None
    for _, i, j in sorted(sized, reverse=True):
        message = view[i]
        parts = list(message.results)
        part = parts[j]
        text = stub(host, part, calls_of[i].get(part.tool_call_id), cited=cited)
        parts[j] = part.model_copy(update={
            "content": "[Replaced by its stub so this conversation fits your window; the receipt "
                       "holds every byte.]\n" + text,
            "figures": [], "documents": []})
        view[i] = ToolResultMessage(results=parts)
        replaced += 1
        first = i if first is None else min(first, i)
        if _estimate(host, view) + _tokens(_definitions_chars(definitions)) <= line:
            break
    if first is not None:
        view = view[:first] + strip_thinking(view[first:])
    return view, replaced


async def compact(
    host: ContextHost, messages: Sequence[Any], *, task_index: int | None,
    definitions: Sequence[Mapping[str, Any]], reason: str, number: int,
    keep_task: bool = True, task_receipt: str | None = None, use_fork: bool = True,
    trace: Callable[[dict], None] | None = None,
) -> Compaction:
    """One compaction of ``messages`` (the unit's live conversation, every round complete): code
    gathers what it restates (the pinned task and rulings, the milestones, the conversation with
    the human and the team, the coding links, the call stubs, each with its tag), the fork writes
    where the work stands and how it got there (reading the tag index code wrote, so its paragraph
    cites moments that exist), then code builds the record. The fork's answer is never discarded
    for its content (ruling 2026-11-20): an answer missing a section is asked once more, then kept
    with the missing sections as ``None``; its handle, value and tag problems are marked in place.
    Only a fork that raises, or returns no structured answer twice, leaves a record without its
    sections. ``keep_task``: the task message stays as itself after the system prompt (a compaction
    inside a turn); at a turn boundary the session's first task is pinned word for word and a later
    round's briefing is the fork's to summarise. ``use_fork`` false: code alone."""
    from auto_research.env import compaction_config

    cfg = compaction_config()
    member = host.member()
    window = host.window(member) if isinstance(member, RoleModelConfig) else None
    line = _forced_line(host, member, window)
    task_index = _task_of(host, messages, task_index)
    gathered = _gather(host, messages, task_index=task_index, keep_task=keep_task)
    sections: Mapping[str, Any] | None = None
    problems: list[str] = []
    notes: list[str] = []
    attempts: list[dict[str, Any]] = []
    fork_input = "live"
    view: list = []

    def accept(parsed: Mapping[str, Any]) -> tuple[Mapping[str, Any], list[str]]:
        """The fork's answer with its handle, value and tag problems marked in place, and the notes."""
        checked, found = host.check(parsed)
        found = list(found)
        marked = dict(checked)
        for key in REASONING_SECTIONS:
            if isinstance(marked.get(key), str):
                marked[key], tag_notes = mark_tags(marked[key], gathered.known_tags)
                found += [f"{key}: {n}" for n in tag_notes]
        return marked, found

    async def ask(feedback: str | None) -> Any:
        """One fork call; one that raises is recorded on ``attempts`` and returned as itself."""
        try:
            return await host.fork(view, list(definitions), feedback, gathered.guide)
        except CompactionStopped:
            raise
        except Exception as exc:  # noqa: BLE001 — a failed fork leaves the record it had
            attempts.append({"error": repr(exc)})
            return exc

    if host.fork is not None and use_fork:
        view, replaced = fork_view(host, messages, definitions, line)
        fork_input = "live" if not replaced else f"{replaced} output(s) stubbed to fit"
        feedback: str | None = None
        for attempt in range(2):
            response = await ask(feedback)
            if isinstance(response, BaseException):
                problems = [f"the fork raised: {response!r}"]
                break
            parsed = getattr(response, "parsed", None)
            problems = _fork_sections_ok(parsed)
            attempts.append({"usage": _usage(response), "problems": problems,
                             "parsed": parsed if isinstance(parsed, Mapping) else None})
            if not problems or (attempt == 1 and isinstance(parsed, Mapping)):
                if problems:  # asked twice: what came back is kept, the rest is None
                    parsed = _filled(parsed)
                    notes += [f"kept as returned: {p}" for p in problems]
                    problems = []
                sections, found = accept(parsed)
                notes += found
                break
            feedback = ("Your previous answer was incomplete:\n- " + "\n- ".join(problems)
                        + "\nReturn every section of the schema.")
    links_open = await _open_link_records(host, messages, definitions, gathered)
    ratio = _chars_per_token(host, messages, definitions)

    def build(answer: Mapping[str, Any] | None, bound: int, *,
              traced: bool = False) -> tuple[str, list[FigureRef], Seams, int, list[str]]:
        seams = Seams((trace if trace is not None else host.trace) if traced else None)
        seams.block("c5", "tool declarations", _definitions_chars(definitions), "kept verbatim", "C5")
        seams.placed("c5", "tool declarations", _definitions_chars(definitions), "kept verbatim")
        text, figures = _render(host, messages, gathered, task_index=task_index, reason=reason,
                                number=number, sections=answer, keep_task=keep_task,
                                open_links=links_open, seams=seams, index_entries=bound,
                                team_messages=cfg.recent_team_messages, texts_lines=cfg.texts_lines)
        return text, figures, seams, _record_tokens(text, ratio), list(gathered.unmarked)

    # The record's cap (user rulings 2026-12-01): over it, the fork once more for shorter sections,
    # then older index lines folded (but those needed or cited), then the unit's recorded failure.
    cap, bound = cfg.record_cap_tokens, cfg.index_entries
    text, figures, seams, size, unmarked = build(sections, bound)
    sized = [{"bound": bound, "tokens": size}]
    if size > cap and sections is not None:
        own = _record_tokens("\n".join(str(sections.get(k) or "") for k in FORK_TEXT_SECTIONS)
                             + json.dumps(sections.get("paper_digests") or [], ensure_ascii=False,
                                          default=str), ratio)
        target = max(cap - (size - own), own // 2)
        response = await ask(
            f"The record your sections are part of is about {size:,} tokens, over its cap of "
            f"{cap:,}; your sections take about {own:,} of them. Return every section again, "
            f"shorter: about {target:,} tokens for all of them together, keeping the citations and "
            "tags your next turn needs.")
        if not isinstance(response, BaseException):
            parsed = getattr(response, "parsed", None)
            shorter = _fork_sections_ok(parsed)
            attempts.append({"usage": _usage(response), "problems": shorter,
                             "parsed": parsed if isinstance(parsed, Mapping) else None,
                             "shorter": True})
            if not shorter:
                answer, found = accept(parsed)
                built = build(answer, bound)
                sized.append({"bound": bound, "tokens": built[3], "shorter": True})
                if built[3] < size:  # an answer no shorter than the first is not taken
                    sections, (text, figures, seams, size, unmarked) = answer, built
                    notes += found
    while size > cap and bound > 0:
        bound //= 2
        text, figures, seams, size, unmarked = build(sections, bound)
        sized.append({"bound": bound, "tokens": size})
    if size > cap:
        raise ContextTooLarge(
            f"{host.label}: the compaction record is ~{size:,} tokens, over its cap of {cap:,}, "
            "with the fork's sections shortened and every index line folded that the fork neither "
            "needs nor cites (context exhausted)")
    if trace is not None or host.trace is not None:  # the trace holds the record built, once
        text, figures, seams, size, unmarked = build(sections, bound, traced=True)
    notes += [f"needed: {h} names no index line of this record" for h in unmarked]
    if len(sized) > 1:
        notes.append("the record was over its cap: " + "; ".join(
            f"{'shorter sections, ' if s.get('shorter') else ''}{s['bound']} index lines: "
            f"~{s['tokens']:,} tokens" for s in sized))
    result = Compaction(text=text, figures=figures, mode="fork" if sections is not None else "code",
                        sections=sections, problems=problems, attempts=attempts, after={},
                        before={}, fork_input=fork_input, notes=notes, keep_task=keep_task,
                        task_index=task_index, guide=gathered.guide, record_tokens=size,
                        chars_per_token=ratio)
    result.inventory = seams.report()
    result.before = dict(result.inventory["before"])
    result.after = dict(result.inventory["after"])
    return result


def _filled(sections: Mapping[str, Any]) -> dict[str, Any]:
    """``sections`` with every missing or empty text section as ``None`` and the lists well formed."""
    out = dict(sections)
    for key in FORK_TEXT_SECTIONS:
        if not isinstance(out.get(key), str) or not out[key].strip():
            out[key] = "None"
    out["needed"] = [h for h in out.get("needed") or () if isinstance(h, str)]
    out["paper_digests"] = [d for d in out.get("paper_digests") or ()
                            if isinstance(d, Mapping) and isinstance(d.get("handle"), str)
                            and isinstance(d.get("digest"), str)]
    return out


def _task_of(host: ContextHost, messages: Sequence[Any], task_index: int | None) -> int | None:
    """The turn's task: ``task_index`` when it names a user message the host reads as the task (or
    a text it does not recognise); else the last such user message before the turn's first model
    turn — never a notice, a human's or a member's text, or an earlier record."""
    def is_task(i: int | None) -> bool:
        return (i is not None and 0 <= i < len(messages)
                and isinstance(messages[i], ModelMessage) and messages[i].role == "user"
                and not is_compaction_message(messages[i])
                and host.classify(messages[i]) == "other")

    if is_task(task_index):
        return task_index
    found = None
    for i, message in enumerate(messages):
        if isinstance(message, ModelResponse):
            break
        if is_task(i):
            found = i
    return found if found is not None else task_index


# ── what code gathers before the fork ───────────────────────────────────────────────────────


@dataclass
class _Entry:
    """One line of a record block with its moment (``None``: not placed) and, for the thread, who
    spoke to whom."""

    moment: Moment | None
    text: str


@dataclass
class _Gathered:
    """Everything code restates, gathered from the conversation, the previous record and the unit
    before the fork runs (the fork reads the tag index, ``guide``)."""

    carried: dict[str, dict[str | None, str]]
    timeline: Timeline | None
    first_task: str | None = None
    first_task_moment: Moment | None = None
    rulings: list[_Entry] = field(default_factory=list)
    thread: list[_Entry] = field(default_factory=list)
    others: list[_Entry] = field(default_factory=list)
    briefings: list[str] = field(default_factory=list)
    summaries: list[str] = field(default_factory=list)
    stubs: list[_Entry] = field(default_factory=list)
    old_calls: list[_Entry] = field(default_factory=list)
    filed: list[_Entry] = field(default_factory=list)
    links: list[dict[str, Any]] = field(default_factory=list)
    blocks: list[tuple[str, str, float, str, str, str]] = field(default_factory=list)
    #: A text with a member, by its block's index: its words (normalised), so a text the record
    #: folds to one line is accounted as transformed.
    text_keys: dict[int, str] = field(default_factory=dict)
    figures_named: dict[str, Any] = field(default_factory=dict)
    known_tags: set[str] = field(default_factory=set)
    guide: str = ""
    ledger_thread: bool = False
    ledger_words: set[str] = field(default_factory=set)
    #: Handles the fork's ``needed`` names that no index line carries (noted on the compaction).
    unmarked: list[str] = field(default_factory=list)
    first_bound: datetime | None = None


def _not_in_ledger(host: ContextHost, g: _Gathered, message: Any) -> bool:
    """Whether a text shown to the unit must join the thread from the conversation: always without
    a ledger thread; with one, only when the ledger holds no text of the same words (whole texts
    compared, normalised)."""
    if not g.ledger_thread:
        return True
    spoken = host.speaker(message)
    return spoken is not None and " ".join(spoken[1].split()) not in g.ledger_words


def _speaker_entry(host: ContextHost, message: Any, moment: Moment | None) -> _Entry | None:
    spoken = host.speaker(message)
    if not spoken:
        return None
    sender, words = spoken
    return _Entry(moment, f"{sender} → you: \"{_indent(words.strip())}\"")


def _sent_entry(call: Any, moment: Moment | None) -> _Entry:
    args = dict(call.arguments or {})
    return _Entry(moment, f"you → {args.get('to') or '?'}: \"{_indent(str(args.get('text') or '').strip())}\"")


def _is_link_call(host: ContextHost, call: Any, moment: Moment | None,
                  timeline: Timeline | None, in_link: bool = False) -> bool:
    """A call the coding pipeline answers (it folds into its link's record): the chain's calls, a
    text to the coder, a wait while a link is open (named on its ledger line, inside a link's
    window, or after a chain call while a link is still open)."""
    name, args = getattr(call, "name", ""), dict(getattr(call, "arguments", None) or {})
    if name in host.link_tools or (name == "message" and args.get("to") == "coder"):
        return True
    if name == "wait_for_reply":
        if in_link or (moment is not None and moment.link is not None):
            return True
        return timeline is not None and moment is not None and timeline.link_at(moment.at) is not None
    return False


#: The calls an old record names that the coding pipeline answered (folded into its links).
_OLD_LINK_CALLS = ("author_chain", "submit_for_review", "respond_to_review")
_OLD_INDEX = re.compile(r"^\[earlier output\] (\S+) returned")


def _old_record_lines(text: str) -> list[str]:
    """What a seat sent members in an old earlier-turn record (``--- you ---``), as thread lines.
    Its other calls are listed by their outputs' index lines (:func:`_old_result`); its own words
    are the fork's to summarise."""
    thread = []
    for line in text.split("\n"):
        if not line.startswith("→ you called "):
            continue
        name, _, raw = line[len("→ you called "):].partition(" ")
        try:
            args = json.loads(raw) if raw.strip().startswith("{") else {}
        except ValueError:
            args = {}
        if name == "message" and args.get("to") != "coder":
            thread.append(f"you → {args.get('to') or '?'}: \"{_indent(str(args.get('text') or '').strip())}\"")
    return thread


def _old_result(host: ContextHost, text: str) -> str | None:
    """An old record's index line as the record's index line (``tool → receipt``); ``None`` for
    what the coding pipeline, the channel or a report tool answered."""
    first = text.strip().partition("\n")[0]
    m = _OLD_INDEX.match(first)
    name = m.group(1) if m else ""
    if name in _OLD_LINK_CALLS or name in host.draft_tools or name == "message" or \
            first.startswith(("Delivered to ", "Report written.", "Turn ended.")):
        return None
    view = _VIEW_HANDLE.search(text)
    return f"{name or 'tool'} → {(view.group(1) or view.group(2)) if view else NO_RECEIPT}"


def _approx(moment: Moment | None) -> Moment | None:
    """A moment an old record holds only by its place after another: that one's round, marked
    inferred, with no time."""
    if moment is None:
        return None
    return Moment(round=moment.round if moment.round.startswith("~") else "~" + moment.round)


def _gather(host: ContextHost, messages: Sequence[Any], *, task_index: int | None,
            keep_task: bool) -> _Gathered:
    """Code's part of the record, gathered before the fork: each block reported to the seam later
    (``blocks``: class, label, size, fate with a fork, fate without, where), the tag index the fork
    reads (``guide``) and the tags the record holds (``known_tags``)."""
    timeline = host.timeline()
    g = _Gathered(carried=_carried(messages), timeline=timeline)
    g.links = list(host.links() or [])
    # A wait after the chain's calls while a link is still open waits on the coder.
    open_link = any(link.get("status") == "open" for link in g.links)
    seen_chain = False
    linked: set[str] = set()
    calls: dict[str, Any] = {}
    results: list[tuple[Any, Any]] = []
    first_model = next((i for i, m in enumerate(messages) if isinstance(m, ModelResponse)),
                       len(messages))

    def block(cls: str, label: str, chars: float, fate: str, where: str,
              code_fate: str | None = None) -> None:
        g.blocks.append((cls, label, chars, fate, code_fate or fate, where))

    # The conversation with the human and the team comes whole from the seat's ledger when it has
    # one (every text shown or delivered, tagged, whatever a cut or a compaction removed); else from
    # the conversation and the previous record.
    g.ledger_thread = timeline is not None and timeline.texts is not None
    if g.ledger_thread:
        for text in timeline.texts:
            entry = _Entry(text["moment"], f"{text['sender']} → {text['recipient']}: "
                                           f"\"{_indent(str(text['words']).strip())}\"")
            g.thread.append(entry)
            g.ledger_words.add(" ".join(str(text["words"]).split()))
            if text["sender"] == "human":
                g.rulings.append(entry)
    # Each user message's latest possible moment: the next model call after it.
    bound: list[datetime | None] = [None] * len(messages)
    upcoming: datetime | None = None
    for i in range(len(messages) - 1, -1, -1):
        message = messages[i]
        if isinstance(message, ModelResponse) and timeline is not None:
            made = next((timeline.calls[c.id] for c in message.tool_calls if c.id in timeline.calls), None)
            upcoming = made.at if made is not None and made.at is not None else upcoming
        bound[i] = upcoming
    g.first_bound = bound[0] if bound else None

    def user_moment(i: int, message: Any) -> Moment | None:
        return timeline.user(str(message.content), bound[i]) if timeline is not None else None

    for i, message in enumerate(messages):
        if isinstance(message, ModelResponse):
            calls = {c.id: c for c in message.tool_calls}
            if message.content:
                block("c2", "the unit's visible text", len(message.content), "summarised by the fork",
                      "How you got here", "dropped (no fork)")
            opaque = sum(len(json.dumps(p, default=str)) for p in message.provider_parts
                         if isinstance(p, dict) and p.get("type") in THINKING_TYPES | {"reasoning"})
            if opaque:
                block("c2", "thinking (opaque)", opaque, "read by the fork (opaque)",
                      "How you got here", "dropped (no fork)")
            for c in message.tool_calls:
                moment = timeline.calls.get(c.id) if timeline is not None else None
                size = len(_args(c, None))
                if c.name == "message" and dict(c.arguments or {}).get("to") != "coder":
                    if not g.ledger_thread:
                        g.thread.append(_sent_entry(c, moment))
                    said = str(dict(c.arguments or {}).get("text") or "")
                    if dict(c.arguments or {}).get("to") != "human":
                        g.text_keys[len(g.blocks)] = " ".join(said.split())
                    words = len(said)
                    block("c4", "a text you sent", words, "kept verbatim", H_THREAD)
                    block("runtime", "the call around a text you sent", max(0, size - words),
                          "dropped (runtime text)", "")
                elif _is_link_call(host, c, moment, timeline, open_link and seen_chain):
                    seen_chain = seen_chain or c.name in host.link_tools
                    linked.add(c.id)
                    block("c3", f"call {c.name}", size, "folded into its coding link's record", H_LINKS)
                elif c.name in host.draft_tools:
                    block("c3", f"call {c.name} (a draft)", size,
                          "superseded (a plain-text copy in the seat's folder)", H_CALLS)
                else:
                    block("c1", f"call {c.name} (arguments)", size, "stubbed by code", H_CALLS)
        elif isinstance(message, ToolResultMessage):
            results.extend((p, calls.get(p.tool_call_id)) for p in message.results)
        elif isinstance(message, ModelMessage) and message.role == "system":
            block("c5", "system prompt", len(message.content), "kept verbatim", "C5")
        elif isinstance(message, ModelMessage) and message.role == "user":
            content = str(message.content)
            moment = user_moment(i, message)
            if i == task_index:
                if keep_task:
                    block("c4", "the task", len(content), "kept verbatim", "the task, as itself")
                else:
                    _turn_boundary_task(host, g, message, moment, block)
            elif is_compaction_message(message):
                for h2, subs in parse_compaction(content).items():
                    for h3, body in subs.items():
                        cls = _RECORD_CLASS.get(h2, "c3")
                        if h2 == H_PATH:
                            fate, code_fate = "summarised by the fork", "dropped (no fork)"
                        elif h2 == H_STANDS:
                            fate, code_fate = "summarised by the fork", "carried verbatim"
                        else:
                            fate = code_fate = "carried verbatim"
                        block(cls, f"previous record: {(h3 or h2).strip('-= ')}", len(body), fate,
                              h3 or h2, code_fate)
                g.known_tags |= set(TAG_PATTERN.findall(content))
            else:
                kind = host.classify(message)
                if kind == "coder":
                    block("c3", "a text from the coder", len(content),
                          "folded into its coding link's record", H_LINKS)
                elif kind in ("peer", "human"):
                    entry = _speaker_entry(host, message, moment)
                    if entry is not None:
                        if _not_in_ledger(host, g, message):
                            g.thread.append(entry)
                            if kind == "human":
                                g.rulings.append(entry)
                        said = (host.speaker(message) or ("", ""))[1]
                        if kind == "peer":
                            g.text_keys[len(g.blocks)] = " ".join(said.split())
                        block("c4", f"a {kind} text", len(said), "kept verbatim", H_THREAD)
                        block("runtime", "the channel's framing of a text", max(0, len(content) - len(said)),
                              "dropped (runtime text)", "")
                    else:
                        g.others.append(_Entry(moment, content))
                        block("c4", "a text shown to the unit", len(content), "summarised by the fork",
                              H_SHOWN, "folded to one line by code")
                elif kind == "earlier":
                    _earlier_record(host, g, message, block)
                elif kind == "other":
                    if i < first_model and not keep_task:
                        g.briefings.append(content)
                        block("c4", "an earlier briefing", len(content), "summarised by the fork",
                              H_STANDS, "carried verbatim")
                    else:
                        g.others.append(_Entry(moment, content))
                        block("c4", "a text shown to the unit", len(content), "summarised by the fork",
                              H_SHOWN, "folded to one line by code")
                else:
                    block("runtime", "a runtime text", len(content), "dropped (runtime text)", "")

    # Calls (B11): every result as its index line, but the channel's texts (the thread) and what
    # the coding pipeline answered (its link's record).
    for part, call in results:
        size = len(part.content or "")
        moment = (timeline.calls.get(part.tool_call_id) or timeline.results.get(part.tool_call_id)
                  ) if timeline is not None else None
        if call is not None and call.name == "message" and dict(call.arguments or {}).get("to") != "coder":
            block("c4", "the channel's answer to a text you sent", size, "dropped (runtime text)", "")
            continue
        if part.tool_call_id in linked or (call is None and part.name in host.link_tools):
            block("c3", f"result of {part.name}", size, "folded into its coding link's record", H_LINKS)
            continue
        if (part.name == "turn_end" and not part.is_error):
            g.filed.append(_Entry(timeline.results.get(part.tool_call_id) if timeline else moment,
                                  "you filed your report"))
        g.stubs.append(_Entry(moment, index_entry(host, part, moment, call)))
        block("c1", f"result of {part.name}", size, "stubbed by code", H_CALLS)
        for d in part.documents:
            g.figures_named[f"doc:{id(d)}"] = (d, host.document_label(d))

    _guide(host, g)
    return g


def _turn_boundary_task(host: ContextHost, g: _Gathered, message: Any, moment: Moment | None,
                        block: Callable[..., None]) -> None:
    """At a turn boundary the turn's own task is the session's first task (pinned) when none is
    pinned yet; else an earlier round's briefing, which the fork summarises."""
    content = str(message.content)
    figures = list(getattr(message, "figures", None) or ())
    if figures:
        named = [host.figure_label(f) or Path(f.path).name for f in figures]
        content += (f"\n[Figures attached to this task: {', '.join(named)}; view_receipt shows each "
                    "again.]")
    pinned = g.carried.get(H_PINNED, {}).get(S_FIRST_TASK) or g.first_task
    if pinned is None:
        g.first_task, g.first_task_moment = content, moment
        block("c4", "the task", len(content), "kept verbatim", H_PINNED)
    else:
        g.briefings.append(content)
        block("c4", "the task (an earlier round's briefing)", len(content), "summarised by the fork",
              H_STANDS, "carried verbatim")


def _earlier_record(host: ContextHost, g: _Gathered, message: Any,
                    block: Callable[..., None]) -> None:
    """An old earlier-turn record or summary, carried by class (ruling 2026-11-20: never dropped):
    its first task pinned, its texts with members in the thread (placed by the timeline when it
    holds them), its calls as stubs placed after the moment before them, its summaries as they
    were written; what the coding pipeline, the channel or a report tool answered folds away."""
    last: Moment | None = None
    for part_kind, text in host.earlier_parts(message):
        label = f"earlier record: {part_kind}"
        if part_kind == "task":
            if g.first_task is None and S_FIRST_TASK not in g.carried.get(H_PINNED, {}):
                g.first_task = text
                g.first_task_moment = (g.timeline.user(text, g.first_bound)
                                       if g.timeline is not None else None)
                last = g.first_task_moment or last
                block("c4", label, len(text), "carried verbatim", H_PINNED)
            else:
                moment = g.timeline.user(text, g.first_bound) if g.timeline is not None else None
                last = moment or last
                g.briefings.append(text)
                block("c4", label, len(text), "summarised by the fork", H_STANDS, "carried verbatim")
        elif part_kind in ("peer", "human"):
            moment = g.timeline.user(text, g.first_bound) if g.timeline is not None else None
            last = moment or last
            entry = _speaker_entry(host, ModelMessage(role="user", content=text), moment or _approx(last))
            if entry is not None:
                if _not_in_ledger(host, g, ModelMessage(role="user", content=text)):
                    g.thread.append(entry)
                    if part_kind == "human":
                        g.rulings.append(entry)
                block("c4", label, len(text), "carried verbatim", H_THREAD)
            else:
                g.others.append(_Entry(moment or _approx(last), text))
                block("c4", label, len(text), "summarised by the fork", H_SHOWN, "folded to one line by code")
        elif part_kind == "coder":
            block("c3", label, len(text), "folded into its coding link's record", H_LINKS)
        elif part_kind == "text":
            g.others.append(_Entry(_approx(last), text))
            block("c4", label, len(text), "summarised by the fork", H_SHOWN, "folded to one line by code")
        elif part_kind == "wrote":
            if not g.ledger_thread:
                g.thread += [_Entry(_approx(last), t) for t in _old_record_lines(text)]
            block("c3", label, len(text), "summarised by the fork", H_PATH, "dropped (no fork)")
        elif part_kind == "result":
            line = _old_result(host, text)
            if line is None:
                block("c3", label, len(text), "folded into its coding link's record", H_LINKS)
            else:
                g.old_calls.append(_Entry(_approx(last), line))
                block("c1", label, len(text), "stubbed by code", H_CALLS)
        elif part_kind == "summary":
            g.summaries.append(text)
            block("c3", label, len(text), "carried verbatim", H_EARLIER)
        else:
            block("runtime", label, len(text), "dropped (runtime text)", "")


def _link_moment(link: Mapping[str, Any], key: str) -> Moment:
    return Moment(round=str(link.get("round") or "r?"), at=link.get(key), link=link.get("link"))


def _milestones(g: _Gathered) -> list[_Entry]:
    """One line per brief filed, link opened and closed (commit or rejection), CI pipeline or co-lead
    rejection, human ruling and report filed, oldest first."""
    out: list[_Entry] = []
    for link in g.links:
        n, tool, brief = link.get("link"), link.get("tool") or "?", link.get("brief_id") or "?"
        if link.get("opened") is not None or link.get("status") == "open":
            out.append(_Entry(_link_moment(link, "opened"), f"coding link {n} opened on brief {brief} ({tool})"))
        for at, text in link.get("events") or ():
            out.append(_Entry(Moment(round=str(link.get("round") or "r?"), at=at, link=n), text))
        status = link.get("status")
        if status == "committed":
            out.append(_Entry(_link_moment(link, "closed"),
                              f"coding link {n} committed {str(link.get('commit_sha') or '')[:10]} ({tool})"))
        elif status and status != "open":
            reason = str(link.get("reason") or "no mergeable tool").rstrip(".")
            out.append(_Entry(_link_moment(link, "closed"),
                              f"coding link {n} ended uncommitted ({tool}): {reason[:200]}"))
    for entry in g.rulings:
        out.append(_Entry(entry.moment, "the human ruled (its words are pinned above under this tag)"))
    out += [_Entry(e.moment, e.text) for e in g.filed]
    return sorted(out, key=lambda e: (e.moment is None or e.moment.at is None,
                                      e.moment.at if e.moment is not None and e.moment.at else 0))


def _guide(host: ContextHost, g: _Gathered) -> None:
    """The tag index the fork reads after its instruction, oldest first: each moment the record will
    name (the task, the conversation's lines, the coding links, the calls, the milestones), so its
    trajectory cites moments that exist."""
    lines: list[str] = []

    def add(moment: Moment | None, what: str, **how: bool) -> None:
        if moment is None:
            return
        label = tag(moment, **how)
        g.known_tags.add(label)
        lines.append(f"{label} {what}")

    add(g.first_task_moment, "your first task")
    for e in g.thread:
        add(e.moment, e.text.split("\n", 1)[0][:100])
    for link in g.links:
        if link.get("opened") is not None:
            add(_link_moment(link, "opened"), f"coding link {link.get('link')} opened", link=True)
        if link.get("closed") is not None:
            add(_link_moment(link, "closed"), f"coding link {link.get('link')} closed ({link.get('status')})",
                link=True)
    for e in g.stubs:
        add(e.moment, e.text.split(" → ", 1)[0].split("] ", 1)[-1][:80], turn=True)
    for e in _milestones(g):
        add(e.moment, e.text[:100], link=e.moment is not None and e.moment.link is not None)
    if lines:
        g.guide = ("The moments of this session you can cite in `trajectory`, as the record writes "
                   "their tags (the earlier record's tags count too):\n" + "\n".join(lines))


async def _open_link_records(host: ContextHost, messages: Sequence[Any],
                             definitions: Sequence[Any], g: _Gathered) -> dict[int, str]:
    """Each coding link still open: where it stands, written by a fork of that link's conversation
    only (``ContextHost.link_fork``); ``{}`` without one."""
    out: dict[int, str] = {}
    if host.link_fork is None:
        return out
    for link in g.links:
        if link.get("status") != "open":
            continue
        try:
            summary = await host.link_fork(messages, list(definitions), link)
        except CompactionStopped:
            raise
        except Exception:  # noqa: BLE001 — a failed fork leaves the link's facts standing alone
            summary = None
        if summary:
            out[int(link.get("link") or 0)] = summary
    return out


# ── the record ──────────────────────────────────────────────────────────────────────────────


def _rounds(entries: Sequence[_Entry], carried: str | None = None) -> str:
    """Lines grouped under their round's header (``---- r2 · 2026-11-05 ----``), oldest first,
    after the carried block (a round the carried block ends in keeps its header)."""
    out = [carried] if carried and carried.strip() else []
    last = None
    if carried:
        headers = [line for line in carried.split("\n") if _H3.match(line)]
        last = headers[-1] if headers else None
    for e in entries:
        header = _round_header(e.moment)
        if e.moment is not None and e.moment.at is None and last is not None and (
                last.startswith(f"---- {e.moment.round.lstrip('~')} ")
                or last.startswith(f"---- {e.moment.round} ")):
            header = last  # an old record's line, placed only after the moment before it
        if header != last:
            out.append(header)
            last = header
        out.append(f"- {tag(e.moment)} {e.text}" if not e.text.startswith("- ") else e.text)
    return "\n".join(out)


def _new_lines(carried: str | None, lines: Sequence[str]) -> list[str]:
    """``lines`` past what the carried block already holds, counting each line: a line carried once
    is written again only for a second event of the same words."""
    from collections import Counter

    held = Counter((carried or "").split("\n"))
    out = []
    for line in lines:
        if held[line] > 0:
            held[line] -= 1
        else:
            out.append(line)
    return out


def _said(line: str) -> str:
    """The words of one thread or ruling line (``- [tag] sender → you: "words"``), normalised."""
    words = line.split(": ", 1)[-1].strip()
    if words.startswith('"') and words.endswith('"'):
        words = words[1:-1]
    return " ".join(words.split())


def _link_block(link: Mapping[str, Any], open_summary: str | None) -> tuple[str, str]:
    """An open coding link's record: its facts by code (submissions, the CI pipeline's last result
    and failing checks, the co-lead's verdict and issues) and where it stands, a fork of the link's
    conversation (a closed link is one line, :func:`_link_line`)."""
    n, round_ = link.get("link"), link.get("round") or "r?"
    heading = (f"---- L{n} · {round_} · {link.get('tool') or '?'} (brief {link.get('brief_id') or '?'})"
               " · open ----")
    lines = [f"- {tag(_link_moment(link, 'opened'), link=True)} opened"]
    gate = link.get("gate") or {}
    if gate:
        failing = [str(c) for c in gate.get("failing_checks") or ()]
        lines.append("- CI pipeline, last run: " + ("passed" if gate.get("passed") else "failed")
                     + (f"; failing checks: {', '.join(failing)}" if failing else ""))
    review = link.get("review") or {}
    if review:
        issues = [str(i) for i in review.get("issues") or ()]
        lines.append("- co-lead, last verdict: " + ("approved" if review.get("approved")
                                                    else "changes requested")
                     + ("; issues:\n    - " + "\n    - ".join(_indent(i) for i in issues) if issues else ""))
    if link.get("submissions_used") is not None:
        cap = link.get("submission_cap")
        lines.append(f"- submissions used: {link['submissions_used']}" + (f" of {cap}" if cap else ""))
    if open_summary:
        lines.append(f"- where it stands (a fork of this link's conversation): {_indent(str(open_summary).strip())}")
    else:
        lines.append("- where it stands: the link is still open; its conversation so far is in "
                     "the ledger")
    if link.get("inferred"):
        lines.append("- (this record was rebuilt from an older ledger; its link number is inferred)")
    return heading, "\n".join(lines)


def _items(text: str | None) -> list[str]:
    """A block's ``- `` items, each with its continuation lines unindented (the item's text)."""
    items: list[list[str]] = []
    for line in (text or "").split("\n"):
        if line.startswith("- "):
            items.append([line[2:]])
        elif items and line.startswith("    "):
            items[-1].append(line[4:])
        elif items and not line.strip():
            items[-1].append("")
    return ["\n".join(item).strip() for item in items]


#: How a text the runtime delivered opens (``run_control.InboxEntry.render``).
_SHOWN_HEAD = re.compile(r"^\[(Report|Brief|Answer) from ([^\]]+?)(?: to your job (\S+))?\]")
#: The runtime's words delivering a filed report or answer (``units.spawn``), and those delivering
#: none: what a shown text's line says of its outcome.
_FILED = re.compile(r"filed its (?:report|answer) [^\n]*?, status (\w+):")
_UNFILED = ("ended without a report", "ended without an answer", "out of turns")


def _shown_line(host: ContextHost, entry: _Entry) -> str:
    """A text the unit was shown, as one line: its tag, what it is and who sent it, its status, the
    receipts it cites, and the file holding its words (``ContextHost.keep_shown``)."""
    text = str(entry.text).strip()
    head = _SHOWN_HEAD.match(text)
    what = (f"{head.group(1).lower()} from {head.group(2)}"
            + (f" (job {head.group(3)})" if head.group(3) else "")) if head else "a text"
    filed = _FILED.search(text) if head and head.group(1) != "Brief" else None
    first = text.split("\n", 1)[0]
    unfiled = (next((words for words in _UNFILED if words in first), None)
               if head and head.group(1) != "Brief" and not filed else None)
    handles = list(dict.fromkeys(_HANDLE_IN_TEXT.findall(text)))
    facts = ([f"status {filed.group(1).lower()}"] if filed
             else [f"status failed ({unfiled})"] if unfiled else [])
    facts.append(f"cites {', '.join(handles)}" if handles else "names no receipt")
    name = (f"{head.group(1).lower()}_{re.sub(r'[^A-Za-z0-9_.-]', '_', head.group(2))}" if head
            else "text") + "_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:10] + ".txt"
    where = host.keep_shown(text, name)
    return (f"- {tag(entry.moment)} {what}: {'; '.join(facts)}"
            + (f"; its words: {where}" if where else f"; {len(text):,} characters, not kept as a file"))


def _link_line(link: Mapping[str, Any]) -> str:
    """A closed coding link as one line (user ruling 2026-12-02): its outcome, the CI pipeline's last
    result and the co-lead's last verdict; an uncommitted one with its reason in a few words."""
    n, tool = link.get("link"), link.get("tool") or "?"
    if link.get("status") == "committed":
        words = [f"finished: committed {str(link.get('commit_sha') or '')[:10]}"]
    else:
        status = str(link.get("status") or "")
        why = _few_words(str(link["reason"])) if link.get("reason") else "no reason recorded"
        words = [f"ended uncommitted{f' ({status})' if status not in ('', 'uncommitted') else ''}: {why}"]
    gate, review = link.get("gate") or {}, link.get("review") or {}
    if gate:
        words.append("CI " + ("passed" if gate.get("passed") else "failed"))
    if review:
        words.append("co-lead " + ("approved" if review.get("approved") else "requested changes"))
    return f"- [{link.get('round') or 'r?'} L{n} coding of {tool} {'; '.join(words)}]"


def _carried_link_line(heading: str, body: str) -> str:
    """A closed link an older record wrote as a block (``---- L3 · r2 · tool (brief …) · outcome
    ----``), as one line."""
    parts = heading.strip("- ").split(" · ")
    n = parts[0].lstrip("L") if parts else "?"
    round_ = parts[1] if len(parts) > 1 else "r?"
    tool = parts[2].split(" (brief", 1)[0] if len(parts) > 2 else "?"
    outcome = parts[-1] if parts else ""
    if outcome.startswith("committed"):
        words = [f"finished: {outcome}"]
    else:
        why = next((line.split(":", 1)[1] for line in body.split("\n")
                    if line.startswith("- why it ended:")), "no reason recorded")
        words = [f"ended uncommitted: {_few_words(why)}"]
    for line in body.split("\n"):
        if line.startswith("- CI pipeline, last run: "):
            words.append("CI " + line.split(": ", 1)[1].split(";", 1)[0])
        elif line.startswith("- co-lead, last verdict: "):
            verdict = line.split(": ", 1)[1].split(";", 1)[0]
            words.append("co-lead " + ("approved" if verdict == "approved" else "requested changes"))
    return f"- [{round_} L{n} coding of {tool} {'; '.join(words)}]"


def _few_words(text: str, limit: int = 80) -> str:
    """A reason's first sentence, at most ``limit`` characters."""
    first = " ".join(str(text).split()).split(". ", 1)[0].rstrip(".")
    return first if len(first) <= limit else first[:limit].rsplit(" ", 1)[0] + "…"


def _render(
    host: ContextHost, messages: Sequence[Any], g: _Gathered, *, task_index: int | None, reason: str,
    number: int, sections: Mapping[str, Any] | None, keep_task: bool, open_links: Mapping[int, str],
    seams: Seams, index_entries: int, team_messages: int, texts_lines: int,
) -> tuple[str, list[FigureRef]]:
    """The record (B1–B14), in order: head, pinned, milestones, the conversation, the coding links,
    where the work stands, how you got here, the calls, the paper digests, the resume line. The
    calls are listed one index line each, the last ``index_entries`` of them and every one the
    fork needs or cites; the last ``team_messages`` texts with the team are word for word; the
    newest ``texts_lines`` texts shown and closed coding links one line each."""
    forked = sections is not None
    carried = g.carried
    # B5+6 The conversation with the human and the team, one thread, time-ordered; older texts with
    # the team one line each (decided first: their blocks are accounted as transformed).
    carried_thread = None if g.ledger_thread else _block_text(carried.get(H_THREAD))
    thread, folded = _fold_team(_rounds(g.thread, carried_thread), team_messages)
    for k, (cls, label, chars, fate, code_fate, where) in enumerate(g.blocks):
        chosen = fate if forked else code_fate
        if g.text_keys.get(k) in folded:
            chosen = "folded to one line by code"
        seams.block(cls, label, chars, chosen, where if forked or chosen != "dropped (no fork)" else "")
        if fate == "kept verbatim" and where in ("C5", "the task, as itself"):
            seams.placed(cls, label, chars, "kept verbatim")
    needed = set((sections or {}).get("needed") or ())
    digested = {str(d.get("handle", "")).split(" [", 1)[0]
                for d in (sections or {}).get("paper_digests") or ()}
    for d, paper in g.figures_named.values():
        seams.block("c1", "a document a tool opened", document_tokens(d) * CHARS_PER_TOKEN,
                    "summarised by the fork" if paper and paper in digested
                    else "dropped (view_receipt reopens it)", H_DIGESTS)
    blocks: list[tuple[str, list[tuple[str | None, str]], str]] = []

    # B2 Pinned: the session's first task, then every human ruling, word for word.
    pinned = carried.get(H_PINNED, {})
    first = pinned.get(S_FIRST_TASK)
    first_heading = S_FIRST_TASK
    if first is None and g.first_task is not None:
        # Indented, so no line of the task can open a heading of the record.
        body = "    " + _indent(prose(g.first_task).strip())
        first = (f"{tag(g.first_task_moment)}" + (f" · {_date(g.first_task_moment)}"
                                                   if _date(g.first_task_moment) else "")
                 + "\n" + body) if g.first_task_moment else body
    ruling_lines = [f"- {tag(e.moment)} {e.text}" for e in g.rulings]
    if g.ledger_thread:  # the ledger holds every ruling of the session, tagged
        rulings_text = _join(*ruling_lines)
    else:
        rulings_text = pinned.get(S_RULINGS)
        if rulings_text and rulings_text.startswith(RULINGS_NOTE):
            rulings_text = rulings_text[len(RULINGS_NOTE):].lstrip("\n")
        known = {_said(line) for line in [*(rulings_text or "").split("\n- "), *ruling_lines]}
        for direction, text in host.exchange() or ():
            words = " ".join(str(text).split())
            if direction == "from" and words and words not in known:
                ruling_lines.append(f"- [~r?] human → you: \"{_indent(str(text).strip())}\"")
                known.add(words)
        rulings_text = _join(rulings_text, *_new_lines(rulings_text, ruling_lines))
    if rulings_text and not rulings_text.startswith(RULINGS_NOTE):
        rulings_text = RULINGS_NOTE + "\n" + rulings_text
    blocks.append((H_PINNED, [(first_heading, first or ""), (S_RULINGS, rulings_text)],
                   "by code, word for word"))

    # B3 Milestones.
    ms_lines = [f"- {tag(e.moment, link=e.moment is not None and e.moment.link is not None)} {e.text}"
                for e in _milestones(g)]
    if g.timeline is not None:  # every milestone comes again from the ledger: two events, two lines
        milestones = _join(*ms_lines)
    else:
        carried_ms = _block_text(carried.get(H_MILESTONES))
        milestones = _join(carried_ms, *_new_lines(carried_ms, ms_lines))
    blocks.append((H_MILESTONES, [(None, milestones)], "by code"))

    blocks.append((H_THREAD, [(None, thread)], "by code, word for word"))

    # Other texts shown (a child's report, a brief, an answer, a text not recognised): one line each,
    # the whole text kept where the unit reads it (user ruling 2026-12-02); earlier briefings word for
    # word when no fork summarised them.
    carried_shown = (carried.get(H_SHOWN) or {}).get(None)
    old_items = [_Entry(None, item) for item in _items(_block_text(carried.get(H_OTHER)))]
    shown = "\n".join(_fold_older(_join(carried_shown, *_new_lines(carried_shown, [
        _shown_line(host, e) for e in [*old_items, *g.others]])).split("\n"), _SHOWN_COUNT, _shown_count,
        texts_lines))
    briefings = "" if forked else _join((carried.get(H_SHOWN) or {}).get(S_BRIEFINGS),
                                         *["- " + _indent(prose(t).strip()) for t in g.briefings])
    blocks.append((H_SHOWN, [(None, shown), (S_BRIEFINGS, briefings)], "by code, one line each"))

    # B7′ Coding links: a closed one one line by code (user ruling 2026-12-02); an open one its
    # facts and its fork's summary.
    link_blocks: list[tuple[str | None, str]] = []
    rendered, closed = set(), []
    for link in g.links:
        rendered.add(f"---- L{link.get('link')} · {link.get('round') or 'r?'}")
        if (link.get("status") or "open") == "open":
            link_blocks.append(_link_block(link, open_links.get(int(link.get("link") or 0))))
        else:
            closed.append(_link_line(link))
    # The unit's links (its ledger's) are its whole session: a carried line or count only stands
    # when the unit holds none (review C1-3: re-folding them double-counted).
    carried_closed = None if g.links else (carried.get(H_LINKS) or {}).get(None)
    for heading, body in (carried.get(H_LINKS) or {}).items():
        if heading in (None, S_CHAIN):
            continue
        key = " · ".join(heading.split(" · ", 2)[:2])
        if key in rendered:
            continue
        if heading.rstrip("- ").endswith("· open"):
            link_blocks.insert(0, (heading, body))
        else:
            closed.insert(0, _carried_link_line(heading, body))
    lines = [*(carried_closed or "").split("\n"), *closed]
    link_blocks.insert(0, (None, "\n".join(_fold_older(lines, _LINKS_COUNT, _links_count, texts_lines))))
    chain = host.chain()
    if chain:
        link_blocks.append((S_CHAIN, chain))
    blocks.append((H_LINKS, link_blocks, "by code; an open link's state by its fork"))

    # B9 Where the work stands; B10 How you got here (the fork, or carried without one).
    if forked:
        stands = [(f"---- {SECTION_TITLES[k]} ----", str(sections[k]).strip()) for k in PROGRESS_SECTIONS]
        path = [(None, str(sections["trajectory"]).strip())]
        blocks.append((H_STANDS, stands, "the fork"))
        blocks.append((H_PATH, path, "the fork"))
    else:
        previous = carried.get(H_STANDS, {})
        stands = [(h, b) for h, b in previous.items() if b]
        if stands:
            stands.insert(0, (None, "(Carried from the previous compaction; this one was written by "
                                    "the runtime alone.)"))
        blocks.append((H_STANDS, stands, "carried from the previous record"))
        blocks.append((H_PATH, [(None, _block_text(carried.get(H_PATH)))],
                       "carried from the previous record"))

    # B11 Calls: an index line per call (carried, then old records' lines, then this span's), the
    # fork's needed marked (a fork's answer replaces the marks an earlier one left); then the lines
    # past the bound folded, but those needed or cited by the fork's words.
    carried_calls = _terse_lines(_block_text(carried.get(H_CALLS)), keep_marks=not forked)
    calls_text = _rounds([*g.old_calls, *g.stubs], "\n".join(carried_calls))
    lines, marked = [], set()
    for line in calls_text.split("\n"):
        m = _INDEX_LINE.match(line)
        if m and m.group(3) in needed and m.group(3) not in marked:
            marked.add(m.group(3))  # the first line naming it: the call that made it
            if NEEDED_MARK not in line:
                line += f" · {NEEDED_MARK}"
        lines.append(line)
    g.unmarked = sorted(needed - marked)
    cited_tags = set(TAG_PATTERN.findall("\n".join(
        b for h2, body, _origin in blocks if h2 in (H_STANDS, H_PATH) for _h3, b in body if b)))
    calls_text = "\n".join(_bound_index(lines, index_entries, cited_tags))
    blocks.append((H_CALLS, [(None, calls_text)], "by code (index)"))

    # B13 Paper digests.
    # One digest per paper (user ruling 2026-12-02): a newer digest of a paper replaces the older.
    by_paper: dict[str, str] = {}
    for item in _items(_block_text(carried.get(H_DIGESTS))):
        by_paper[item.split(": ", 1)[0].strip()] = "- " + _indent(item)
    for d in (sections or {}).get("paper_digests") or ():
        handle = str(d["handle"]).strip()
        by_paper.pop(handle, None)
        by_paper[handle] = f"- {handle}: " + _indent(str(d["digest"]).strip())
    digests = _join(*by_paper.values())
    blocks.append((H_DIGESTS, [(None, digests)], "the fork"))
    blocks.append((H_EARLIER, [(None, _join(_block_text(carried.get(H_EARLIER)), *g.summaries))],
                   "carried verbatim"))

    # B1 head line, then the blocks, then B14 the resume line and where the report copies are.
    now = None
    if g.timeline is not None:  # a turn-boundary record is written for the turn opening now
        now = g.timeline.now if keep_task or g.timeline.next is None else g.timeline.next
    head = (f"{COMPACTION_HEAD} (compaction {number}; {reason}"
            + (f"; {tag(now)}" if now is not None and now.at is not None else "") + "). Everything after "
            + ("your task above" if keep_task else "your system prompt")
            + " is replaced by this record: your first task and the human's rulings, word for word; "
            "the milestones; your conversation with the human and the team (your latest texts with "
            "the team word for word, each earlier one a line); the other texts you were shown, one "
            "line each, each one's words kept in a file; your coding links; where the "
            "work stands and how you got here, in your own words"
            + ("" if forked else " (this time carried, as the runtime wrote the record alone)")
            + "; an index of your calls, each naming the receipt that holds its result (view_receipt "
            "opens it). Tags read [round t<model call> L<coding link> @local time].]")
    out = [head]
    framing = len(head)
    for h2, body_blocks, origin in blocks:
        body = [(h3, b) for h3, b in body_blocks if b and b.strip()]
        if not body:
            continue
        out += ["", h2]
        framing += len(h2)
        for h3, b in body:
            if h3:
                out.append(h3)
                framing += len(h3)
            out.append(b.strip("\n"))
            seams.placed(_RECORD_CLASS[h2], (h3 or h2).strip("-= "), len(b.strip("\n")), origin)
    # B14: the resume line, naming where the seat's reports are kept as plain text.
    copies = host.copies()
    resume = RESUME_LINE + (f" Your reports of this session (each result and brief, as it stands) "
                            f"are plain-text files under {copies}; read_file opens each."
                            if copies else "")
    out += ["", resume]
    framing += len(resume)
    seams.placed("runtime", "record heading, section titles, resume line", framing, "by code")
    return "\n".join(out), _carry_figures(host, messages, task_index=task_index, keep_task=keep_task,
                                          needed=needed, seams=seams)


def _carry_figures(host: ContextHost, messages: Sequence[Any], *, task_index: int | None,
                   keep_task: bool, needed: set[str], seams: Seams) -> list[FigureRef]:
    """The newest figure sets ride the record within the image budget (rulings B6.3, B8), the
    figures of results the fork marked needed first; every other figure is named with its call's
    result by view_receipt."""
    sets: list[list[FigureRef]] = []
    sources: list[tuple[str, FigureRef]] = []
    first: list[FigureRef] = []
    for message in messages:
        if isinstance(message, ModelMessage) and message.role == "user" and message.figures:
            sources += [("c4", f) for f in message.figures]
            # Within a turn the task keeps its own figures; at a turn boundary they count too.
            if is_compaction_message(message) or not keep_task:
                sets.append(list(message.figures))
        elif isinstance(message, ToolResultMessage):
            for p in message.results:
                sources += [("c1", f) for f in p.figures]
                if p.figures:
                    sets.append(list(p.figures))
                    if host.result_label(p) in needed:
                        first += list(p.figures)
    kept_sets = keep_newest(sets)
    named = {f.sha256 for f in first}
    carried_figures = list(first) + [f for f in kept_sets if f.sha256 not in named]
    on_task = set()
    if keep_task and task_index is not None:
        on_task = {f.sha256 for f in getattr(messages[task_index], "figures", None) or ()}
    riding = {f.sha256 for f in carried_figures} | on_task
    for cls, f in sources:
        cost = image_tokens(f.path) * CHARS_PER_TOKEN
        seams.block(cls, "a figure", cost,
                    "kept verbatim" if f.sha256 in riding else "dropped (view_receipt reopens it)",
                    "figures" if f.sha256 in riding else H_CALLS)
    for f in carried_figures:
        seams.placed("c1", "a figure", image_tokens(f.path) * CHARS_PER_TOKEN,
                     "carried within the image budget")
    for f in (getattr(messages[task_index], "figures", None) or () if keep_task and task_index
              is not None else ()):
        seams.placed("c4", "a figure on the task", image_tokens(f.path) * CHARS_PER_TOKEN,
                     "kept verbatim")
    return carried_figures


# ── the triggers ────────────────────────────────────────────────────────────────────────────


def _rounds_since_compaction(messages: Sequence[Any], task_index: int | None) -> bool:
    """Whether a model turn lies after the latest compaction message (or the task)."""
    start = task_index if task_index is not None else -1
    for i in range(len(messages) - 1, -1, -1):
        if is_compaction_message(messages[i]):
            start = max(start, i)
            break
    return any(isinstance(m, ModelResponse) for m in messages[start + 1:])


def _key_label(member: Any) -> str | None:
    try:
        from auto_research.models.keys import key_pool

        return key_pool(member.provider).active_label()
    except Exception:  # noqa: BLE001 — no pool reads as no rotation
        return None


def trigger(host: ContextHost, messages: Sequence[Any], session: Mapping[str, Any],
            member: Any, definitions: Sequence[Any]) -> tuple[str | None, int]:
    """``(reason, estimated prompt tokens)``: ``forced``, ``media``, ``cold`` or ``None``."""
    from auto_research.env import compaction_config

    cfg = compaction_config()
    appended = messages[session.get("sent_len", len(messages)):]
    estimate = (session.get("prompt_tokens") or 0) + _estimate(host, appended)
    if not session.get("prompt_tokens"):
        estimate = _estimate(host, messages) + _tokens(_definitions_chars(definitions))
    line = _forced_line(host, member, host.window(member))
    if line is not None and estimate >= line:
        return "forced", estimate
    task_index = session.get("task_index")
    if media_trigger(member, messages, [messages[task_index]] if task_index is not None else []):
        return "media", estimate
    last = session.get("last_call_at")
    if last is not None and session.get("refills", 0) < REFILLS_TO_STOP:
        ttl = cfg.cache_ttl_s.get(member.provider, cfg.cache_ttl_s.get("default", 300))
        rotated = session.get("key_label") is not None and _key_label(member) != session["key_label"]
        if (time.time() - last > ttl or rotated) and estimate >= cfg.cold_min_tokens:
            return "cold", estimate
    return None, estimate


def compaction_due(
    host: ContextHost, messages: Sequence[Any], session: dict[str, Any], *,
    definitions: Sequence[Mapping[str, Any]], busy: Callable[[], bool] | None = None,
) -> tuple[str | None, int]:
    """``(reason, estimated prompt tokens)`` when a trigger fires on the live conversation, else
    ``(None, estimate)``: compaction on, a model member, a round since the last compaction, then
    :func:`trigger`. ``busy()`` (the lead's open coding link) holds only a cold-cache compaction.
    A runtime's driver asks this first, so it stops the runtime before :func:`compact_turn` runs."""
    from auto_research.env import compaction_config

    member = host.member()
    if not compaction_config().enabled or not isinstance(member, RoleModelConfig):
        return None, 0
    if "since" not in session:
        open_session(messages, session)
    if not _rounds_since_compaction(messages, session.get("task_index")):
        return None, 0
    reason, estimate = trigger(host, messages, session, member, definitions)
    if reason == "cold" and busy is not None and busy():
        return None, estimate  # a cold cache waits for the link; the window and the media limits do not
    return reason, estimate


async def compact_turn(
    host: ContextHost, action: str, turn_id: str, messages: list, session: dict[str, Any], *,
    definitions: Sequence[Mapping[str, Any]], busy: Callable[[], bool] | None = None,
    rebase: Callable[[int], None] | None = None, due: tuple[str | None, int] | None = None,
) -> bool:
    """Compact the live conversation when a trigger fires (see the module docstring); ``True`` if it
    did. The conversation becomes the system prompt, the turn's task and the compaction message,
    recorded as a ``rewrite`` part (``op: "compact"``, ``version`` 2) the ledger replays.

    ``busy()`` (the lead's open coding link) holds only a cold-cache compaction: a forced or a
    media-pressure one runs (user ruling 2026-11-20: no round outgrows the window, an open link is
    written by a fork of its own conversation). ``rebase(index)`` is told where the compaction
    record now sits, so whatever held a position in the old conversation (the chain driver's mark)
    re-anchors on it. ``due``: :func:`compaction_due`'s answer when the caller already asked it."""
    reason, estimate = due if due is not None else compaction_due(
        host, messages, session, definitions=definitions, busy=busy)
    if reason is None:
        return False
    member = host.member()
    task_index = session.get("task_index")
    if reason == "forced":
        # The thrash breaker: a forced compaction soon after the previous one is a refill.
        recent = session.get("since", 0) <= REFILL_CALLS and session.get("compactions", 0) > 0
        session["refills"] = session.get("refills", 0) + 1 if recent else 0
    number = session.get("compactions", 0) + 1
    result = await compact(host, messages, task_index=task_index, definitions=definitions,
                           reason=reason, number=number, task_receipt=session.get("task_receipt"))
    window = host.window(member)
    restated_c45 = result.after["c5"] + result.after["c4"]
    if window and restated_c45 >= window:
        raise ContextTooLarge(
            f"{host.label}: what the runtime restates word for word (system prompt, tools, task and "
            f"the texts sent to the unit: ~{restated_c45:,} tokens) is larger than the window "
            f"({window:,} tokens)")
    task_index = result.task_index
    head = [i for i, m in enumerate(messages) if isinstance(m, ModelMessage) and m.role == "system"]
    head = head[:next((k for k, i in enumerate(head) if i != k), len(head))]
    part = {"op": "compact", "version": 2, "head": head, "task": task_index,
            "message": result.text, "figures": list(result.figures)}
    messages[:] = apply_compaction(messages, part)
    session["task_index"] = len(head) if task_index is not None else None
    session["since"] = 0
    session["prompt_tokens"] = 0
    session["sent_len"] = 0
    session["compactions"] = number
    session["cache_pending"] = number
    if rebase is not None:
        rebase(len(messages) - 1)
    await host.record(
        f"{host.label}.{action}.compaction", level=3,
        summary=(f"{host.label} compacted its conversation ({reason}; {result.mode}; "
                 f"~{sum(result.before.values()):,} → ~{sum(result.after.values()):,} tokens)"),
        data={**_compaction_data(result, reason, number, estimate, window),
              **host.part("rewrite", turn=turn_id, **part)},
    )
    return True


def _compaction_data(result: Compaction, reason: str, number: int, estimate: int,
                     window: int | None) -> dict[str, Any]:
    before, after = sum(result.before.values()), sum(result.after.values())
    return {
        "trigger": reason, "number": number, "mode": result.mode, "prompt_tokens": estimate,
        "window": window, "before": result.before, "after": result.after,
        "freed_share": round((before - after) / window, 4) if window else None,
        "problems": result.problems, "notes": result.notes, "attempts": result.attempts,
        "fork_input": result.fork_input, "reconciliation": result.inventory.get("reconciliation"),
        "record_tokens": result.record_tokens,
        "chars_per_token": round(result.chars_per_token, 3) if result.chars_per_token else None,
        "sections": dict(result.sections) if result.sections is not None else None,
    }


# ── the turn boundary ───────────────────────────────────────────────────────────────────────


@dataclass
class Earlier:
    """The unit's latest earlier turn, rebuilt from its ledger, for :func:`history_seed`:
    ``through`` its id, ``messages`` its conversation as it ended, ``definitions`` the tools its
    last model call declared, ``task_receipt`` its task's receipt."""

    through: str
    messages: list
    definitions: list = field(default_factory=list)
    task_receipt: str | None = None


def _complete(messages: Sequence[Any]) -> list:
    """``messages`` without a trailing assistant turn whose calls were never answered."""
    out = list(messages)
    while out and isinstance(out[-1], ModelResponse) and (
        out[-1].tool_calls or out[-1].has_unresolved_server_tool
    ):
        out.pop()
    return out


def _turn_task(messages: Sequence[Any]) -> int | None:
    """The turn's task: its last user message before its first model turn."""
    task = None
    for i, message in enumerate(messages):
        if isinstance(message, ModelResponse):
            break
        if isinstance(message, ModelMessage) and message.role == "user":
            task = i
    return task


async def history_seed(
    host: ContextHost, *, prompt: str, earlier: Earlier | None
) -> tuple[list, dict | None]:
    """The unit's opening messages for its next turn, and the base to record: the earlier turn
    compacted by the same mechanism as within a turn (the fork over its conversation with the tools
    its last call declared), as ``[system, compaction message]``. Recorded whole in the next turn's
    seed (``view`` ``compacted``, ``count`` 0). ``([], None)`` without an earlier turn."""
    if earlier is None:
        return [], None
    messages = _complete(earlier.messages)
    from auto_research.env import compaction_config

    previous = sum(1 for m in messages if is_compaction_message(m))
    number = previous + 1
    # The fork reads an earlier turn of at least the cold-cache floor; a smaller one is compacted by
    # code alone (a fork costs a call over the whole turn; below the floor it buys little).
    size = _estimate(host, messages) + _tokens(_definitions_chars(earlier.definitions))
    result = await compact(host, messages, task_index=_task_of(host, messages, None),
                           definitions=earlier.definitions, reason="turn boundary", number=number,
                           keep_task=False, task_receipt=earlier.task_receipt,
                           use_fork=size >= compaction_config().cold_min_tokens)
    member = host.member()
    window = host.window(member) if isinstance(member, RoleModelConfig) else None
    await host.record(
        f"{host.label}.history.compaction", level=3,
        summary=(f"{host.label} compacted its earlier turns ({result.mode}; "
                 f"~{sum(result.before.values()):,} → ~{sum(result.after.values()):,} tokens)"),
        data={**_compaction_data(result, "turn boundary", number, sum(result.before.values()),
                                 window), "through": earlier.through},
    )
    opening = [
        ModelMessage(role="system", content=prompt),
        ModelMessage(role="user", content=result.text, figures=result.figures),
    ]
    return opening, {"through": earlier.through, "view": "compacted", "count": 0,
                     "compaction": number}


# ── the hooks ───────────────────────────────────────────────────────────────────────────────


class ContextBookkeeping(Hook):
    """Each response's provider context edits recorded, a refused thinking block dropped (B6.5),
    the session counters the compaction reads (``sent_len``, ``prompt_tokens``, ``since``, the last
    call's time and key), and after a compaction the next call's cache tokens recorded
    (``<label>.<action>.compaction_cache``)."""

    def __init__(self, host: ContextHost) -> None:
        self.host = host

    async def after_model(self, ctx: LoopContext, response: ModelResponse) -> None:
        await record_context_edits(self.host, response, ctx.action)
        if any(e.get("type") == "thinking_dropped" for e in response.context_edits):
            await drop_thinking(self.host, ctx.action, ctx.turn_id, ctx.messages)
        session = _opened(ctx)
        session["sent_len"] = len(ctx.messages)
        usage = getattr(response, "usage", None)
        session["prompt_tokens"] = (
            (usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens)
            if usage is not None else 0
        )
        session["since"] = session.get("since", 0) + 1
        session["last_call_at"] = time.time()
        member = self.host.member()
        if isinstance(member, RoleModelConfig):
            session["key_label"] = _key_label(member)
        pending = session.pop("cache_pending", None)
        if pending is not None:
            await self.host.record(
                f"{self.host.label}.{ctx.action}.compaction_cache", level=4,
                summary=(f"{self.host.label}: the call after compaction {pending} wrote "
                         f"{_usage(response).get('cache_write_tokens', 0):,} cache tokens"),
                data={"number": pending, "usage": _usage(response)},
            )


class ContextCompaction(Hook):
    """At the top of each iteration: the cut ``cut()`` hands over (the lead's coding span, B14 (c)),
    then, unless the injection hold rule holds, :func:`compact_turn` over the tools the last call
    declared — before the inbox drain, so a text the model has not seen is never compacted.
    ``cut()`` returns the pending cut (an async callable over the messages), taking it, or
    ``None``; ``busy()`` holds a cold-cache compaction (the lead's open coding link);
    ``rebase(index)`` re-anchors what held a position in the conversation on the new record."""

    def __init__(
        self, host: ContextHost, *,
        cut: Callable[[], Callable[[list], Awaitable[None]] | None] | None = None,
        busy: Callable[[], bool] | None = None,
        rebase: Callable[[list, int], None] | None = None,
    ) -> None:
        self.host = host
        self.cut = cut
        self.busy = busy
        self.rebase = rebase

    async def before_turn(self, ctx: LoopContext) -> None:
        pending = self.cut() if self.cut is not None else None
        if pending is not None:
            await pending(ctx.messages)
            # The cut shrank the conversation: the last prompt's size no longer describes it, so the
            # trigger estimates it again from what is left.
            session = _opened(ctx)
            session["prompt_tokens"] = 0
            session["sent_len"] = min(int(session.get("sent_len", 0)), len(ctx.messages))
        if not ctx.held():
            rebase = ((lambda index: self.rebase(ctx.messages, index))
                      if self.rebase is not None else None)
            await compact_turn(self.host, ctx.action, ctx.turn_id, ctx.messages, _opened(ctx),
                               definitions=ctx.tools.definitions(), busy=self.busy, rebase=rebase)


__all__ = [
    "COMPACTION_HEAD",
    "Compaction",
    "CompactionStopped",
    "ContextBookkeeping",
    "ContextCompaction",
    "ContextHost",
    "ContextTooLarge",
    "DEFAULT_SUMMARY_NOTE",
    "Earlier",
    "FORK_LIST_SECTIONS",
    "Moment",
    "NEEDED_MARK",
    "NO_RECEIPT",
    "TAG_PATTERN",
    "Timeline",
    "FORK_TEXT_SECTIONS",
    "IMAGE_BUDGET_COUNT",
    "IMAGE_BUDGET_TOKENS",
    "IMAGE_LOW_WATER_COUNT",
    "IMAGE_LOW_WATER_TOKENS",
    "KEEP_RECENT_TURNS",
    "MAX_IMAGE_TOKENS",
    "MAX_LONG_EDGE",
    "MEDIA_BYTES_FRACTION",
    "MEDIA_IMAGES_FRACTION",
    "PDF_PAGE_TOKENS",
    "PROGRESS_SECTIONS",
    "REASONING_SECTIONS",
    "RESTATED_END",
    "RESTATED_MARK",
    "RESUME_LINE",
    "THINKING_TYPES",
    "UNREADABLE_IMAGE_TOKENS",
    "apply_compaction",
    "Seams",
    "compact",
    "compact_turn",
    "compaction_due",
    "document_tokens",
    "drop_thinking",
    "fork_view",
    "has_server_compaction",
    "history_seed",
    "image_tokens",
    "index_entry",
    "is_compaction_message",
    "is_discovery_turn",
    "keep_newest",
    "mark_tags",
    "media_trigger",
    "open_session",
    "parse_compaction",
    "prose",
    "record_context_edits",
    "restated",
    "strip_thinking",
    "stub",
    "summary_message",
    "tag",
    "trigger",
    "without_restated",
]

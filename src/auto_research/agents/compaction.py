"""The roles' side of context management (rulings B6, B13, B14 of 2026-10-18; C4; Phase 3 step 1,
B5; class-based compaction B5b, user rulings 2026-11-19; the record layout B5c, 2026-11-20).

The mechanism — the compaction, its record, its triggers and replay, the thinking strip, provider
context edits, the image budget, the turn-boundary seed — is the harness's
(``auto_research.harness.context``). What stays here names receipts, reports, the chain, the ledger
or the human channel, handed to the harness through :func:`context_host`:

* the **fork** (:func:`fork_call`): the seat's own model over its unchanged live conversation plus the
  compaction instruction (``prompts/session_compactor.md``) and the tag index, its tools declared and
  refused, the sections through native structured output (:class:`CompactionSections`);
* the **check** of the fork's answer (:func:`check_sections`): every handle a receipt of this run,
  an unknown one marked in place (a number typed outside a citation is text, value boxes 2026-11-28);
* the seat's **moments** (:func:`seat_timeline`: each turn's pass and round, each call, result and
  text shown, from the run ledger) and its **coding links** (:func:`seat_links`: each link's facts
  and the lead's own summary, from the ledger's rows), both read up to a replay's bound;
* an **open link's record** (:func:`open_link_record`): a fork of that link's conversation only;
  a closed link's (:func:`link_narrative`): the lead's own fork at the link's close;
* who sent a text (:func:`speaker`), the seat's exchange with the human and the folder of its report
  copies (:func:`report_copies_folder`);
* a tool output's receipt (:func:`receipt_label`), a paper's, and whether a receipt grounds a number;
* :func:`earlier_turns` — the seat's earlier turn rebuilt from the run ledger (``agents.history``).

A compaction message is navigation, never evidence: it is a message, not a receipt.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from auto_research.harness import context
from auto_research.harness.context import (  # noqa: F401 — re-exported under the old names
    KEEP_RECENT_TURNS,
    MEDIA_BYTES_FRACTION,
    MEDIA_IMAGES_FRACTION,
    RESTATED_END,
    RESTATED_MARK,
    has_server_compaction,
    is_discovery_turn,
    restated,
    without_restated,
)
from auto_research.models import ModelMessage, ModelResponse, ToolResultMessage

#: How a human's text opens in a seat's conversation (``run_control.InboxEntry.render``).
HUMAN_HEADS = ("[Reply from the human]", "[Human steer]", "[Message from human]")
#: How another member's text opens (``InboxEntry.render``); the human's and a notice's do not count.
_PEER_HEAD = re.compile(r"^\[Message from (?!human\])[^\]]+\]")

#: The heading of a retired segment boundary's summary (old ledgers' replay).
RECEIPT_SUMMARY_NOTE = (
    "[The middle of this turn, condensed by the runtime's summariser. It is a guide to "
    "what happened and where; the receipts it names are the record, and view_receipt "
    "opens each.]"
)


def summary_message(summary: str) -> ModelMessage:
    """A retired segment boundary's summary message, under :data:`RECEIPT_SUMMARY_NOTE`."""
    return context.summary_message(summary, note=RECEIPT_SUMMARY_NOTE)


def apply_compaction(messages: Sequence[Any], part: Mapping[str, Any]) -> list:
    """The conversation after a recorded ``compact`` rewrite (the ledger replay), either shape; a
    retired segment boundary's part recorded without a heading reads :data:`RECEIPT_SUMMARY_NOTE`."""
    return context.apply_compaction(messages, part, note=RECEIPT_SUMMARY_NOTE)


def receipt_label(part: Any) -> str | None:
    """A tool output's receipt handle, if any."""
    return getattr(part, "receipt", None)


def pin_text(
    task_receipt: str | None,
    produced: Sequence[tuple],
    *,
    task: str | None = None,
    earlier_turns: bool = False,
    state: str | None = None,
) -> str:
    """Where the record is, each receipt marked by whether it can back a number (the retired
    segment boundary's pin; kept for its callers)."""
    span = "Your earlier turns were" if earlier_turns else "The earlier part of this turn was"
    lines = [f"{span} condensed into a summary. The record stands in the receipts:"]
    if task:
        lines.append(f"- your task, as this turn began:\n{task}")
    if task_receipt:
        lines.append(f'- your task\'s receipt: view_receipt("{task_receipt}")')
    if produced:
        lines.append("- the outputs your tools produced "
                     f"{'in those turns' if earlier_turns else 'this turn'}, oldest first:")
        for entry in produced:
            tool, handle = entry[0], entry[1]
            grounds = entry[2] if len(entry) > 2 else False
            role = "evidence you can cite" if grounds else "a record of where you looked"
            lines.append(f"  {handle} ({tool}; {role})")
    lines.append("Open a receipt with view_receipt before you rely on a value in it; cite values "
                 "from the evidence receipts they came from.")
    if state:
        lines.append(restated(state))
    return "\n".join(lines)


def human_exchange_text(exchange: Sequence[tuple[str, str]]) -> str:
    """The seat's exchange with the human, word for word, oldest first (C4): ``("to", text)`` for
    what the seat sent, ``("from", text)`` for what the human sent it. The human's texts are
    direction (CLAUDE.md §2b): rulings to follow, never receipts."""
    lines = [
        "Your exchange with the human, word for word, oldest first. The human's texts are "
        "direction for your work: follow each as the ruling it is, and back every value you report "
        "with your receipts."
    ]
    for direction, text in exchange:
        who = "you, to the human" if direction == "to" else "the human, to you"
        body = str(text).strip().replace("\n", "\n    ")
        lines.append(f"- {who}: {body}")
    return "\n".join(lines)


# ── the fork's answer ────────────────────────────────────────────────────────────────────────


class PaperDigest(BaseModel):
    """One paper the conversation opened: its receipt and what the work needs from it."""

    model_config = ConfigDict(extra="forbid")

    handle: str = Field(description="The paper's receipt handle, e.g. lib:p3.")
    digest: str = Field(description=(
        "What the work needs from this paper: its claims and values, each value written as an "
        "attribution with its place, e.g. {{lib:p3 \"4.0 ± 0.2 %\" Table 2}}."))


class CompactionSections(BaseModel):
    """The fork's record of the conversation (the sections of ``prompts/session_compactor.md``).
    Every text section holds "None" when it has nothing."""

    model_config = ConfigDict(extra="forbid")

    analysis: str = Field(description="Your chronological pass over the conversation; discarded.")
    done: str = Field(description="What has been done and found, each value as a citation.")
    open_items: str = Field(description="Open items: questions, checks and requests still open.")
    current_work: str = Field(description=(
        "What you were working on right before this record, with a word-for-word quote of the "
        "latest instruction it serves."))
    next_steps: str = Field(description="The next steps, in order.")
    trajectory: str = Field(description=(
        "One paragraph, oldest first: how the work got here, each step written as because ..., "
        "therefore ..., each citing the tag of its moment from the tag index or a receipt handle; "
        "the paths ruled out and why; the hypotheses you hold."))
    needed: list[str] = Field(description=(
        "Receipt handles whose output your open work needs to read again; their index lines are "
        "marked to reopen with view_receipt."))
    paper_digests: list[PaperDigest] = Field(description="One digest per paper you opened.")


class LinkSummary(BaseModel):
    """The fork's record of one coding link: a closed link's (the lead's own fork) or where an open
    link stands (a fork of that link's conversation)."""

    model_config = ConfigDict(extra="forbid")

    analysis: str = Field(description="Your pass over the coding session; discarded.")
    summary: str = Field(description="One paragraph on the link, addressed to yourself.")


#: How a closed link's record is asked for (the lead's own fork, at the link's close).
CLOSED_LINK_ASK = ("Write the record of the coding link that just closed (the link section of these "
                   "instructions).")
#: How an open link's record is asked for (a fork of that link's conversation, at a compaction).
OPEN_LINK_ASK = ("Write where the coding link above stands now (the open link section of these "
                 "instructions).")


assert tuple(k for k in CompactionSections.model_fields if k != "analysis") == (
    context.FORK_TEXT_SECTIONS + context.FORK_LIST_SECTIONS
), "the fork's schema and the harness's sections drift"


#: How an unknown handle is marked in place in the fork's text (the record is navigation, never
#: evidence: nothing the fork wrote is discarded for a citation problem).
UNKNOWN_HANDLE_MARK = " [no receipt of this run has this handle]"


def _known(role: Any, handle: str) -> bool:
    store = role._history_store()
    try:
        return store is not None and store.get(handle) is not None
    except Exception:  # noqa: BLE001 — an unreadable handle is unknown
        return False


def mark_text(role: Any, text: str) -> tuple[str, list[str]]:
    """``text`` with every citation of an unknown handle marked in place, and the notes: each
    unknown handle. A number written outside a citation is text and stays as written."""
    from auto_research.provenance.syntax import parse, print_text

    notes: list[str] = []

    def marked(cite) -> str | None:  # the record's printer: each citation as written, then its mark
        if _known(role, cite.handle):
            return None
        notes.append(f"{cite.handle} names no receipt of this run (marked in place)")
        return text[cite.start:cite.end] + UNKNOWN_HANDLE_MARK

    printed = print_text(parse(text), marked, lambda written: written)
    return printed, notes


def check_sections(role: Any, sections: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The fork's answer with its problems marked in place, and the notes (ruling 2026-11-20: the
    check never discards the fork's output). An unknown handle in a text is marked; one in
    ``needed`` is left out (nothing to reopen); a digest under an unknown handle is kept with
    its handle marked; a number outside a citation is text and stays as written."""
    marked: dict[str, Any] = dict(sections)
    notes: list[str] = []
    for key in context.FORK_TEXT_SECTIONS:
        if isinstance(marked.get(key), str):
            marked[key], found = mark_text(role, marked[key])
            notes += [f"{key}: {n}" for n in found]
    keep = []
    for handle in marked.get("needed") or ():
        if _known(role, str(handle)):
            keep.append(handle)
        else:
            notes.append(f"needed: {handle} names no receipt of this run (left out)")
    marked["needed"] = keep
    digests = []
    for d in marked.get("paper_digests") or ():
        handle, digest = str(d.get("handle") or ""), str(d.get("digest") or "")
        digest, found = mark_text(role, digest)
        notes += [f"digest {handle}: {n}" for n in found]
        if not _known(role, handle):
            notes.append(f"digest: {handle} names no receipt of this run (marked in place)")
            handle += UNKNOWN_HANDLE_MARK
        digests.append({"handle": handle, "digest": digest})
    marked["paper_digests"] = digests
    return marked, notes


def fork_instruction(guide: str | None = None, ask: str | None = None) -> str:
    """The message a compaction fork reads after the conversation: ``prompts/session_compactor.md``,
    then ``guide`` (the tag index code wrote), then ``ask`` (which record is asked for)."""
    from auto_research.agents.prompts import load_prompt

    instruction = load_prompt("session_compactor")
    if guide:
        instruction += "\n\n" + guide
    return instruction + "\n\n" + (ask or "Write the compaction record now.")


async def fork_call(role: Any, messages: Sequence[Any], definitions: Sequence[Any],
                    feedback: str | None, *, schema: type[BaseModel] = CompactionSections,
                    ask: str | None = None, guide: str | None = None) -> Any:
    """The seat's own model over ``messages`` with the compaction instruction appended: its tools
    declared and refused (``tool_choice="none"``), ``schema`` through native structured output, the
    cached prefix unchanged. ``guide`` (the tag index code wrote) follows the instruction; ``ask``
    closes it (which record is asked for)."""
    from auto_research.agents.roles import _image_viewers

    instruction = fork_instruction(guide, ask)
    # The instruction is the same message on every attempt and a retry's problems follow it, so a
    # retry reads the first attempt's cached prefix whole.
    asked = [*messages, ModelMessage(role="user", content=instruction)]
    if feedback:
        asked.append(ModelMessage(role="user", content=feedback))
    return await role.model.call(
        asked,
        schema=schema, tools=list(definitions) or None, tool_choice="none", cache_prefix=True,
        **_image_viewers(role),
    )


# ── what code restates (C4) and holds (C3) ───────────────────────────────────────────────────


def turn_chain(role: Any) -> Any:
    """The holder's coding chain of its running turn (its coding pipeline's ``chain``, row K4), or
    ``None``."""
    return getattr(getattr(role, "pipeline", None), "chain", None)


def chain_block(role: Any) -> str | None:
    """The holder's chain as the runtime holds it (C3): this turn's chain state, every closed link's
    record stacked one per link, and its briefs of earlier turns."""
    parts: list[str] = []
    chain = turn_chain(role)
    if chain is not None:
        parts.append(chain.state_text())
        records = list(getattr(chain, "link_records", ()) or ())
        if records:
            parts.append("Your closed coding links this turn, one record each, oldest first:\n\n"
                         + "\n\n".join(records))
    earlier = getattr(role, "_earlier_chain", None)
    if earlier:
        parts.append("Your briefs of earlier turns, as they ended:\n"
                     + "\n".join(f"- {line}" for line in earlier))
    return "\n\n".join(parts) or None


def _link_tools() -> frozenset[str]:
    """The calls the coding pipeline answers: they fold into their link's record (B5c)."""
    from auto_research.agents.react import AUTHOR_CHAIN_TOOL, RESPOND_TO_REVIEW_TOOL, SUBMIT_TOOL

    return frozenset({SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL, AUTHOR_CHAIN_TOOL})


def peer_text(message: Any) -> str | None:
    """The text of a user message that is another member's text to the seat, as it was shown."""
    content = str(getattr(message, "content", "") or "")
    return content if _PEER_HEAD.match(content) else None


#: How an earlier-turn record, an old summary or an old pin opens (``agents.history``, the retired
#: segment boundary): user messages the compactor carries as an earlier record.
_EARLIER_HEADS = ("[Your earlier turns in this session, as a record.",
                  "[The middle of this turn, condensed by the runtime's summariser.",
                  "The earlier part of this turn was condensed", "Your earlier turns were condensed",
                  "Your latest calls and what they returned, word for word:")
#: Texts the runtime itself shows a seat, dropped by a compaction: a notice, the note before a
#: turn's figures, a grace countdown, a nudge to file, the notice that the coder stopped.
_RUNTIME_HEADS = ("[Notice]", "The figures that come with this turn's task:",
                  "You have run out of rounds.", "[coder] ")


def classify(message: Any) -> str:
    """What a user message is, for the compaction (ruling 2026-11-20: nothing unrecognised is
    dropped): ``human`` and ``peer`` (kept word for word in the thread), ``coder`` (folded into its
    coding link's record), ``runtime`` (dropped), ``earlier`` (an earlier-turn record or an old summary: carried by class), or
    ``other`` (the task, or any text not recognised: kept)."""
    from auto_research.guard.exit import TERMINAL_REQUIRED_NUDGE

    content = str(getattr(message, "content", "") or "")
    if content.startswith(HUMAN_HEADS):
        return "human"
    if content.startswith((CODER_HEAD, LINK_OUTCOME_HEAD)):
        return "coder"
    if _PEER_HEAD.match(content):
        return "peer"
    if content.startswith(_EARLIER_HEADS):
        return "earlier"
    if content.startswith(_RUNTIME_HEADS) or content.strip() == TERMINAL_REQUIRED_NUDGE.strip():
        return "runtime"
    return "other"


_TRANSCRIPT_ENTRY = re.compile(r"\n(?=--- to you ---\n|--- you ---\n|← )")


def earlier_parts(message: Any) -> list[tuple[str, str]]:
    """An earlier record split by class: ``(kind, text)`` with kind ``task`` (a task payload),
    ``peer``, ``human``, ``text`` (any other text the seat was shown), ``runtime``, ``wrote`` (the
    seat's own visible text and its calls, as the record holds them), ``result`` (an index line:
    already a stub), ``summary`` (an old summary, an old pin, a condensed span)."""
    content = str(getattr(message, "content", "") or "")
    if not content.startswith(_EARLIER_HEADS[0]):
        if content.startswith(_EARLIER_HEADS[4]):
            return [("result", content)]
        return [("summary", content)]
    parts: list[tuple[str, str]] = []
    body = content.split("\n", 1)[1] if "\n" in content else ""
    for chunk in _TRANSCRIPT_ENTRY.split(body):
        if chunk.startswith("--- to you ---\n"):
            text = chunk[len("--- to you ---\n"):]
            kind = {"human": "human", "peer": "peer", "runtime": "runtime", "coder": "coder"}.get(
                classify(ModelMessage(role="user", content=text)), "other")
            if kind == "other":
                kind = "task" if text.lstrip().startswith("{") else "text"
            parts.append((kind, text))
        elif chunk.startswith("--- you ---\n"):
            parts.append(("wrote", chunk[len("--- you ---\n"):]))
        elif chunk.startswith("← "):
            parts.append(("result", chunk[2:]))
        elif chunk.strip():
            parts.append(("summary", chunk))
    return parts


# ── the seat's moments, links and texts, from its ledger (B5c) ───────────────────────────────


#: The guidance the runtime closes a shown text with (``InboxEntry.render``), taken off a quote.
_GUIDANCE = ("(From the human", "(Answer the sender", "Answer it with message(")
#: How the coder's text opens: it belongs to its coding link's record, never the thread.
CODER_HEAD = "[Message from the coder]"
#: How a link's outcome opens when the link closed after a compaction (the cut keeps the record and
#: appends this): it belongs to its coding link's record, which the next compaction rebuilds.
LINK_OUTCOME_HEAD = "[A coding link closed after the compaction record above; its outcome:]"


def _words(body: str) -> str:
    """A shown text's words: the closing guidance paragraph taken off, the receipts it names kept."""
    head, sep, last = body.rpartition("\n\n")
    if sep and last.lstrip().startswith(_GUIDANCE):
        body = head
    return body.strip()


def speaker(message: Any) -> tuple[str, str] | None:
    """The sender and words of a human's or another member's text as the seat was shown it (the
    head and the runtime's closing guidance taken off; the receipts it names kept), or ``None``
    (the coder's texts belong to its coding link)."""
    content = str(getattr(message, "content", "") or "")
    if content.startswith(CODER_HEAD):
        return None
    for head in HUMAN_HEADS:
        if content.startswith(head):
            return "human", _words(content[len(head):])
    m = _PEER_HEAD.match(content)
    if m is None:
        return None
    return m.group(0)[len("[Message from "):-1], _words(content[m.end():])


def _ledger(role: Any) -> tuple[Any, str | None, int | None]:
    """``(the seat's ledger source, its run id, the last row a replay may read)``: the role's monitor
    in a run; a replay names a ledger file and a bound (``_ledger_source``, ``_ledger_until``)."""
    source = getattr(role, "_ledger_source", None)
    monitor = getattr(role, "monitor", None)
    if source is None and monitor is not None and (
            getattr(monitor, "jsonl_path", None) is not None or getattr(monitor, "chatter", 0) >= 10):
        source = monitor
    run_id = getattr(monitor, "run_id", None) if source is monitor else None
    return source, run_id, getattr(role, "_ledger_until", None)


def _local(stamp: Any, place: Mapping[str, Any] | None = None) -> Any:
    """A ledger time (UTC) in the zone the turn recorded (``utc_offset``), else this host's."""
    from datetime import datetime, timedelta, timezone

    if not stamp:
        return None
    try:
        at = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    offset = str((place or {}).get("utc_offset") or "")
    if len(offset) == 5 and offset[0] in "+-" and offset[1:].isdigit():
        sign = 1 if offset[0] == "+" else -1
        zone = timezone(sign * timedelta(hours=int(offset[1:3]), minutes=int(offset[3:])))
        return at.astimezone(zone)
    return at.astimezone()


def seat_timeline(role: Any) -> context.Timeline | None:
    """The seat's moments from its ledger: every turn's start and round (recorded on its turn start,
    or inferred for an older ledger and marked ``~``), each model call's calls, each result, each
    text it was shown, the coding links' windows, and the moment now. ``None`` without a ledger."""
    from auto_research.agents import history

    source, run_id, until = _ledger(role)
    if source is None:
        return None
    actor = getattr(role, "agent_key", None) or role.role
    try:
        rows = history.ledger_events(source, actor, run_id=run_id, until=until)
        places, now_place = history.turn_places(source, actor, run_id=run_id, until=until)
    except Exception:  # noqa: BLE001 — an unreadable ledger costs the tags, never the compaction
        return None
    line = context.Timeline()
    last_at, last_place = None, None
    # Every text the seat was shown from the human or a member and every text it delivered to
    # them, in ledger order: the record's one thread, whatever a cut or a compaction removed.
    texts: list[dict[str, Any]] = []
    sent: dict[str, dict[str, Any]] = {}
    for row in rows:
        part = (row.get("data") or {}).get(history.HISTORY_KEY) or {}
        turn = str(part.get("turn") or "")
        place = places.get(turn, {})
        label = history.place_label(place) if place else "~r?"
        at = _local(row.get("created_at"), place)
        last_at, last_place = at or last_at, place or last_place
        kind = part.get("part")
        if kind == "turn_start":
            line.starts[turn] = context.Moment(label, at)
            for entry in history._loads(part.get("seed_json")):
                message = history.decode_message(entry)
                if isinstance(message, ModelMessage) and message.role == "user":
                    line.users.append((str(message.content), context.Moment(label, at)))
        elif kind == "user":
            shown = str((row.get("data") or {}).get("message") or "")
            line.users.append((shown, context.Moment(label, at)))
            spoken = speaker(ModelMessage(role="user", content=shown))
            if spoken is not None:  # a text from the human or a member, as the seat was shown it
                texts.append({"moment": context.Moment(label, at), "sender": spoken[0],
                              "recipient": "you", "words": spoken[1]})
        elif kind == "model":
            # `t` counts the turn's model calls from one, as its tool_call lines do.
            iteration = (row.get("data") or {}).get("iteration")
            iteration = int(iteration) + 1 if isinstance(iteration, int) else None
            response = history._loads(part.get("response_json")) or {}
            for call in response.get("tool_calls") or ():
                line.calls[str(call.get("id"))] = context.Moment(label, at, turn=iteration)
                args = call.get("arguments") or {}
                if call.get("name") == "message" and args.get("to") not in (None, "coder"):
                    sent[str(call.get("id"))] = {
                        "moment": context.Moment(label, at), "sender": "you",
                        "recipient": str(args.get("to")), "words": str(args.get("text") or "").strip()}
        elif kind == "tool_result":
            data = row.get("data") or {}
            cid = str(data.get("tool_call_id") or "")
            link = data.get("link")
            line.results[cid] = context.Moment(label, at, link=link)
            if cid in sent and not data.get("is_error"):  # a text delivered: in the thread
                texts.append(sent.pop(cid))
            if link is not None and cid in line.calls:
                made = line.calls[cid]
                line.calls[cid] = context.Moment(made.round, made.at, made.turn, link)
    line.links = [{"link": k.get("link"), "round": k.get("round"), "opened": k.get("opened"),
                   "closed": k.get("closed")} for k in seat_links(role)]
    from datetime import datetime, timezone

    now_at = last_at if until is not None else _local(
        datetime.now(timezone.utc).isoformat(), last_place)
    line.now = context.Moment(history.place_label(now_place) if not last_place
                              else history.place_label(last_place), now_at)
    # The place a turn opening now takes (the moment a turn-boundary record is written for).
    line.next = context.Moment(history.place_label(now_place), now_at)
    line.texts = texts
    return line


#: The ledger rows a coding link's record is rebuilt from.
_LINK_EVENTS = ("coder.session_start", "gate.result", "review.result", "commit",
                "analyst.tool.link_record", "analyst.tool.authored", "analyst.tool.compacted",
                "turn_start")


def seat_links(role: Any) -> list[dict[str, Any]]:
    """Every coding link of the lead's session, read from the ledger (up to a replay's bound): each
    one's number (recorded on its rows since B5c, else counted within its lead turn and marked
    inferred), its round, brief and tool, when it opened and closed, the CI pipeline's and the
    co-lead's last results and each rejection, the commit, the submissions, and the summary the
    lead's own fork wrote at its close (an older ledger's from the cut it recorded). ``[]`` for a
    seat that runs no coding chain or has no ledger."""
    from auto_research.agents import history

    if getattr(role, "pipeline", None) is None:
        return []
    source, run_id, until = _ledger(role)
    if source is None:
        return []
    actor = getattr(role, "agent_key", None) or role.role
    try:
        places, _now = history.turn_places(source, actor, run_id=run_id, until=until)
        rows = list(history._all_rows(source, run_id=run_id, until=until,
                                      needles=[f'"{e}' for e in _LINK_EVENTS]))
    except Exception:  # noqa: BLE001 — an unreadable ledger leaves the links to the record
        return []
    links: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    label, counter, place = "r?", 0, {}

    def find(data: Mapping[str, Any]) -> dict[str, Any] | None:
        number = data.get("link")
        if number is not None:
            for link in reversed(links):
                if link["link"] == number and link["round"] == label:
                    return link
        return current

    for row in rows:
        event, data = str(row.get("event") or ""), row.get("data") or {}
        part = data.get(history.HISTORY_KEY) or {}
        if part.get("part") == "turn_start":
            if row.get("actor") == actor and not event.endswith(".resume.turn_start"):
                # A link still open when a later lead turn starts ended with its own turn (an older
                # ledger wrote no record for a stop): never read as open, never forked.
                for link in links:
                    if link["status"] == "open":
                        link.update(status="ended with its turn", inferred=True,
                                    reason="its lead turn ended with the link open (no record of its close)")
                place = places.get(str(part.get("turn") or ""), {})
                label, counter, current = history.place_label(place) if place else "~r?", 0, None
            continue
        at = _local(row.get("created_at"), place)
        if event == "coder.session_start":
            reopened = find(data) if data.get("link") is not None else None
            if (reopened is not None and reopened["link"] == data.get("link")
                    and reopened["status"] in ("open", "stopped")):
                # A link a stop ended is restored at the resume (row K8): open again, the same link.
                reopened.update(status="open", closed=None)
                # The same link's session built again at a resume (row K8: reopened, landed again or
                # adopted), not a new link.
                current = reopened
                continue
            counter += 1
            current = {"link": data.get("link") or counter, "round": label,
                       "brief_id": data.get("brief_id") or data.get("tool_spec_id"),
                       "tool": data.get("tool"), "status": "open", "opened": at, "closed": None,
                       "events": [], "inferred": data.get("link") is None or label.startswith("~")}
            links.append(current)
        elif event == "gate.result" and find(data) is not None:
            link = find(data)
            failing = list(dict.fromkeys(str(c) for c in data.get("failing_checks") or ()))
            link["gate"] = {"passed": data.get("passed"), "failing_checks": failing}
            if not data.get("passed"):
                checks = ", ".join(failing)
                link["events"].append((at, f"CI pipeline rejected a submission of link {link['link']}"
                                           + (f": {checks}" if checks else "")))
        elif event == "review.result" and find(data) is not None:
            link = find(data)
            link["review"] = {"approved": data.get("approved"), "issues": list(data.get("issues") or ())}
            if not data.get("approved"):
                link["events"].append((at, f"co-lead requested changes on link {link['link']}"))
        elif event == "commit" and find(data) is not None:
            find(data)["commit_sha"] = data.get("commit_sha")
        elif event == "analyst.tool.link_record" and row.get("actor") == actor:
            link = find(data)
            if link is not None:
                link.update({k: data.get(k) for k in ("status", "reason", "commit_sha",
                                                     "submissions_used", "submission_cap", "summary")
                             if data.get(k) is not None})
                for key in ("gate", "review"):
                    value = data.get(key)
                    if isinstance(value, Mapping):
                        link[key] = _link_result(key, value)
                link["closed"] = at
        elif event == "analyst.tool.authored" and row.get("actor") == actor and current is not None:
            result = data.get("result") or {}
            if current["status"] == "open" or current.get("closed") is None:
                current["status"] = result.get("status") or current["status"]
                current.setdefault("reason", result.get("reason"))
                current["commit_sha"] = current.get("commit_sha") or result.get("commit_sha")
                current["closed"] = current.get("closed") or at
            current = None
        elif event == "analyst.tool.compacted" and row.get("actor") == actor:
            outcome = without_restated(str(data.get("outcome") or ""))
            for link in links:
                if link.get("summary") or link["round"] != label:
                    continue
                head = f"You dispatched {link.get('tool')}."
                if head in outcome:
                    piece = outcome.split(head, 1)[1].split("You dispatched ", 1)[0]
                    link["summary"] = " ".join((head + piece).split())
                    link["inferred"] = True
    return links


def _link_result(key: str, value: Mapping[str, Any]) -> dict[str, Any]:
    """A gate report's or a review verdict's facts, as the link record shows them."""
    if key == "gate":
        failing = list(dict.fromkeys(
            f"[{c.get('layer')}] {c.get('name')}" for c in
            [*(value.get("layer_a") or ()), *(value.get("layer_b") or ())]
            if isinstance(c, Mapping) and not c.get("passed")))
        return {"passed": value.get("passed"), "failing_checks": failing}
    return {"approved": value.get("approved"), "issues": list(value.get("issues") or ())}


async def open_link_record(role: Any, messages: Sequence[Any], definitions: Sequence[Any],
                           link: Mapping[str, Any]) -> str | None:
    """Where an open coding link stands, written by a fork of that link's conversation only (user
    ruling 2026-11-20): the lead's model over its system prompt, a line naming the link, and what
    followed the call that opened it (thinking left out, since its prefix changed), read within the
    window (``harness.context.fork_view``), the tools declared and refused. ``None`` when the link's
    start is not in the conversation."""
    start = _link_start(role, messages, link)
    if start is None:
        return None
    head = [m for m in messages[:start] if isinstance(m, ModelMessage) and m.role == "system"]
    # After an earlier compaction mid-link, the link so far is that record's entry for it.
    before = ""
    if start > 0 and context.is_compaction_message(messages[start - 1]):
        entries = context.parse_compaction(messages[start - 1].content).get(context.H_LINKS, {})
        found = [(h, b) for h, b in entries.items() if h and h.startswith(f"---- L{link.get('link')} ·")]
        if found:
            before = ("\nWhere it stood at the last compaction of your conversation:\n"
                      + found[-1][0] + "\n" + found[-1][1])
    opening = ModelMessage(role="user", content=(
        f"[Your coding link {link.get('link')} on '{link.get('tool')}' (brief "
        f"{link.get('brief_id')}) opened here. What follows is that link's conversation so far.]"
        + before))
    span = context.strip_thinking(list(messages[start:]))
    if not any(isinstance(m, ModelResponse) for m in span):
        return None
    # Read within the window, as the compaction's own fork reads (``fork_view``): past the forced
    # line, the largest outputs (a paper, a long result) are read as their stubs.
    from auto_research.models.types import RoleModelConfig

    host = context_host(role)
    member = host.member()
    window = host.window(member) if isinstance(member, RoleModelConfig) else None
    view, _replaced = context.fork_view(host, [*head, opening, *span], definitions,
                                        context._forced_line(host, member, window))
    feedback = None
    for _ in range(2):
        response = await fork_call(role, view, definitions, feedback,
                                   schema=LinkSummary, ask=OPEN_LINK_ASK)
        parsed = getattr(response, "parsed", None) or {}
        summary = str(parsed.get("summary") or "").strip() if isinstance(parsed, Mapping) else ""
        if summary:
            marked, _notes = mark_text(role, summary)
            return " ".join(marked.split())
        feedback = "No summary came back. Write the summary field of the schema."
    return None


def _link_start(role: Any, messages: Sequence[Any], link: Mapping[str, Any]) -> int | None:
    """Where an open link's conversation starts in ``messages``: after the answer to the call that
    opened it. The holder's chain knows its open group's mark; else, by the timeline, the chain call
    during which the link opened (made before it opened, answered after) — or, when a cut removed
    that call (a closing call opens the next link and its answer is folded into the rewritten answer
    of the earlier link's opening call), the latest chain call made before the link opened."""
    chain = turn_chain(role)
    groups = dict(getattr(chain, "groups", None) or {}) if chain is not None else {}
    # The group this link is (several may be open, row K5): by its brief, else its number.
    group = next((g for g in groups.values()
                  if (link.get("brief_id") is not None and getattr(g.brief, "id", None) == link.get("brief_id"))
                  or (link.get("brief_id") is None and g.number == link.get("link"))),
                 getattr(chain, "group", None) if len(groups) <= 1 else None)
    if group is not None and chain.messages is messages:
        return group.link_from or group.mark + 1
    line = seat_timeline(role)
    opened = link.get("opened")
    if line is None or opened is None:
        return None
    tools = _link_tools()
    answers: dict[str, int] = {}
    for i, message in enumerate(messages):
        if isinstance(message, ToolResultMessage):
            for part in message.results:
                answers.setdefault(part.tool_call_id, i)
    before: int | None = None
    for message in messages:
        if not isinstance(message, ModelResponse):
            continue
        for call in message.tool_calls:
            made, back = line.calls.get(call.id), line.results.get(call.id)
            if call.name not in tools or call.id not in answers or made is None or made.at is None:
                continue
            if made.at <= opened and back is not None and back.at is not None and back.at >= opened:
                return answers[call.id] + 1          # the call during which the link opened
            if made.at <= opened:
                before = answers[call.id] + 1        # the latest chain call before it opened
    return before


def report_copies_folder(role: Any) -> str | None:
    """The folder holding the seat's report copies (``guard.report.write_report_copies``)."""
    from auto_research.sandbox.workspace import report_copy_dir

    folder = getattr(role, "report_dir", None)
    if folder is None:
        return None
    return str(report_copy_dir(Path(folder) / "report.jsonl"))


def opened_receipt(part: Any, call: Any) -> str | None:
    """The receipt a ``view_receipt`` call opened (its ``handle`` argument), named on its index line
    (user ruling 2026-12-02); ``None`` for any other call, or a handle that is no handle."""
    from auto_research.agents.react import VIEW_RECEIPT_TOOL
    from auto_research.schemas.artifacts import HANDLE_PATTERN

    if getattr(part, "name", None) != VIEW_RECEIPT_TOOL or call is None or getattr(part, "is_error", False):
        return None
    handle = str(dict(getattr(call, "arguments", None) or {}).get("handle") or "").strip()
    return handle if re.fullmatch(HANDLE_PATTERN, handle) else None


#: The folder, inside the report copies' folder, holding the texts a unit was shown (user ruling
#: 2026-12-02: a text the record writes as one line stays readable in full).
SHOWN_FOLDER = "shown"


def keep_shown(role: Any, text: str, name: str) -> str | None:
    """Write ``text`` (a report, brief or answer the seat was shown) as ``name`` in the ``shown``
    folder of its report copies, where ``read_file`` reaches it; the path, or ``None`` when the seat
    keeps no copies or the file cannot be written. Never followed through a link (as the report
    copies)."""
    import os

    folder = report_copies_folder(role)
    if folder is None or "/" in name or name.startswith("."):
        return None
    target = Path(folder) / SHOWN_FOLDER
    try:
        if Path(folder).is_symlink() or target.is_symlink():
            return None
        target.mkdir(parents=True, exist_ok=True)
        fd = os.open(target / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    except OSError:  # no folder to write, or a link planted where the copy goes
        return None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text.rstrip("\n") + "\n")
    return str(target / name)


# ── the role as the harness's context host ───────────────────────────────────────────────────


def context_host(role: Any, provider: Any = None) -> context.ContextHost:
    """``role`` as the harness's context host: its ledger lines (``AgentRole._record``), member,
    window and output limit, the ledger's message form, history parts with figure handles, the fork
    over its own model and its check, the open link's fork, its moments, coding links and exchange
    with the human read from the run ledger, the lead's chain, the folder of its report copies, its
    members' texts, each output's and paper's receipt and what each can ground. Every field reads
    the role when called (``provider`` is accepted for the hooks that pass it)."""
    from auto_research.agents.history import document_entries, encode_message, figure_entries

    def member() -> Any:
        return getattr(getattr(role, "model", None), "config", None)

    def window(config: Any) -> int | None:
        from auto_research.observability.costs import context_window_for

        return context_window_for(config)

    def max_output(config: Any) -> int | None:
        params = dict(getattr(config, "parameters", None) or {})
        value = params.get("max_tokens") or params.get("max_output_tokens")
        return int(value) if value else None

    def part(kind: str, *, turn: str, **extra: Any) -> dict[str, Any]:
        if "figures" in extra:
            extra["figures"] = figure_entries(extra["figures"], role._history_store())
        if "documents" in extra:
            extra["documents"] = document_entries(extra["documents"])
        return role._history_part(kind, turn=turn, **extra)

    async def fork(messages: list, definitions: list, feedback: str | None, guide: str = "") -> Any:
        return await fork_call(role, messages, definitions, feedback, guide=guide)

    async def link_fork(messages: list, definitions: list, link: Mapping[str, Any]) -> str | None:
        return await open_link_record(role, messages, definitions, link)

    def chain() -> str | None:
        held = turn_chain(role)
        parts = [held.state_text()] if held is not None else []
        earlier = getattr(role, "_earlier_chain", None)
        if earlier:
            parts.append("Your briefs of earlier turns, as they ended:\n"
                         + "\n".join(f"- {line}" for line in earlier))
        return "\n\n".join(parts) or None

    def exchange() -> list[tuple[str, str]]:
        return list(role.human_exchange) if hasattr(role, "human_exchange") else []

    def document_label(document: Any) -> str | None:
        finder = getattr(role, "_paper_handle", None)
        return finder(document) if finder is not None else None

    def figure_label(figure: Any) -> str | None:
        (entry,) = figure_entries([figure], role._history_store())
        return entry.get("handle")

    def grounds(handle: str) -> bool:
        check = getattr(role, "_grounds", None)
        return bool(check(handle)) if check is not None else False

    has_model = getattr(getattr(role, "model", None), "call", None) is not None
    return context.ContextHost(
        label=role.role,
        record=role._record,
        member=member,
        window=window,
        encode=encode_message,
        part=part,
        fork=fork if has_model else None,
        check=lambda sections: check_sections(role, sections),
        link_fork=link_fork if has_model else None,
        links=lambda: seat_links(role),
        chain=chain,
        timeline=lambda: seat_timeline(role),
        exchange=exchange,
        copies=lambda: report_copies_folder(role),
        classify=classify,
        speaker=speaker,
        earlier_parts=earlier_parts,
        result_label=receipt_label,
        document_label=document_label,
        figure_label=figure_label,
        grounds=grounds,
        link_tools=_link_tools(),
        draft_tools=frozenset({"write_report", "edit_report", "turn_end"}),
        max_output=max_output,
        opened=opened_receipt,
        keep_shown=lambda text, name: keep_shown(role, text, name),
    )


async def link_narrative(lead: Any, messages: Sequence[Any], definitions: Sequence[Any]) -> str:
    """The lead's own record of a closed coding link: its fork over ``messages`` (every call of the
    last turn answered), its citation problems marked in place (never discarded); "" only when no
    summary came back (asked twice)."""
    feedback = None
    for _ in range(2):
        response = await fork_call(lead, messages, definitions, feedback, schema=LinkSummary,
                                   ask=CLOSED_LINK_ASK)
        parsed = getattr(response, "parsed", None) or {}
        summary = str(parsed.get("summary") or "").strip() if isinstance(parsed, Mapping) else ""
        if summary:
            marked, _notes = mark_text(lead, summary)
            return " ".join(marked.split())
        feedback = "No summary came back. Write the summary field of the schema."
    return ""


# ── the turn boundary ────────────────────────────────────────────────────────────────────────


async def earlier_turns(role: Any) -> context.Earlier | None:
    """The seat's latest earlier turn for the harness's turn-boundary compaction (B2), or ``None``
    for a fresh seed: no ledger to read (recorded), no earlier turn, or a ledger that does not
    rebuild (recorded at level 1). Every figure the session carried is noted by hash
    (``_session_figures``), so a turn's task attaches only the others."""
    monitor = role.monitor
    actor = getattr(role, "agent_key", None) or role.role
    if monitor is None:
        return None
    if getattr(monitor, "jsonl_path", None) is None and getattr(monitor, "chatter", 10) < 10:
        await role._record(
            f"{role.role}.history.unavailable", level=3,
            summary=f"{actor} starts each turn fresh: this run writes no ledger file",
        )
        return None
    from auto_research.agents.history import turn_figure_sets, turns_for

    try:
        turns = await asyncio.to_thread(
            turns_for, monitor, actor, run_id=getattr(monitor, "run_id", None)
        )
    except Exception as exc:  # noqa: BLE001 — an unreadable history costs the context, not the turn
        await role._record(
            f"{role.role}.history.unreadable", level=1,
            summary=f"{actor}'s history could not be rebuilt from the ledger; starting fresh",
            data={"error": repr(exc)},
        )
        return None
    turn = next(reversed(turns.values()), None) if turns else None
    if turn is None or not any(not isinstance(m, ModelMessage) or m.role != "system"
                               for m in turn.messages):
        return None
    role._session_figures = {
        figure.sha256 for t in turns.values()
        for figs in turn_figure_sets(t.messages) for figure in figs
    }
    definitions = next((c.tools for c in reversed(turn.calls) if c.tools is not None), None)
    return context.Earlier(
        through=turn.id,
        messages=list(turn.messages),
        definitions=list(definitions or []),
        task_receipt=turn.task_receipt,
    )


__all__ = [
    "CompactionSections",
    "HUMAN_HEADS",
    "KEEP_RECENT_TURNS",
    "LinkSummary",
    "MEDIA_BYTES_FRACTION",
    "MEDIA_IMAGES_FRACTION",
    "PaperDigest",
    "RECEIPT_SUMMARY_NOTE",
    "RESTATED_END",
    "RESTATED_MARK",
    "apply_compaction",
    "chain_block",
    "turn_chain",
    "check_sections",
    "context_host",
    "earlier_turns",
    "fork_call",
    "fork_instruction",
    "has_server_compaction",
    "human_exchange_text",
    "is_discovery_turn",
    "link_narrative",
    "open_link_record",
    "seat_links",
    "seat_timeline",
    "speaker",
    "peer_text",
    "classify",
    "earlier_parts",
    "mark_text",
    "pin_text",
    "receipt_label",
    "restated",
    "summary_message",
    "without_restated",
]

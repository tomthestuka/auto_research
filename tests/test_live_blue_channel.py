"""Live blue cell of the quick channel between seats (E12): the ping matrix.

Activate with:
    pytest tests/test_live_blue_channel.py --live -s
    AUTO_RESEARCH_CHANNEL_PAIRS='analyst_lead>analyst_worker_0,reviewer>human' ...   # a subset

**What production behaviour it shows.** Real configured models in every seat (resolved through the
configuration pointer, so ``AUTO_RESEARCH_SEATS`` applies), each seat put on the channel through the
production seam ``units.wiring.attach_channel`` with the cost meter installed. The human is an
in-process scripted handler, so no Telegram poller runs (two long-pollers on one bot token 409 each
other). Every seat first takes one short turn and files it, so it has a kept turn. Then for each
ordered pair S→R the sender is steered and resumed: it lists its peers, texts ``ping <nonce>`` to R,
waits, and files with the pong in its own ``turn_end`` summary. R — resumed by the router, never
driven by the test — answers ``pong <nonce>`` in its own ``message``. Each actor's part is asserted
from its own words on the ledger, never from the pipeline reaching a stage (a probe proves
capability, not arrival).

What the channel must refuse is frozen deterministically: a text mints no receipt and widens no
citable scope (``tests/invariants/test_receipts.py::test_a_channel_text_mints_no_receipt_and_widens_no_scope``), a
peer's receipt grounds nothing for another unit
(``tests/invariants/test_citation.py::test_a_receipt_the_unit_was_never_handed_grounds_nothing``),
and a seat's ``turn_end`` is held while a peer it resumed still works
(``tests/test_guard_channel.py::test_turn_end_is_held_while_a_resumed_seat_works_then_accepted``). The
role red cells are ``tests/test_live_red_{reviewer,librarian,lead,worker}.py``.

Artifacts (ledger JSONL + Markdown, a ``matrix.json`` record, one verbatim prompt dump) go under
``logs/dev/E12/<stamp>/`` and are written before any assertion runs.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotenv import load_dotenv

load_dotenv()

pytestmark = pytest.mark.live

STAMP = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
LOG_DIR = Path(__file__).resolve().parents[1] / "logs" / "dev" / "E12" / STAMP
PAIR_TIMEOUT_S = float(os.getenv("AUTO_RESEARCH_CHANNEL_PAIR_TIMEOUT_S", "900"))
SEATS = ("reviewer", "librarian_io", "analyst_lead", "analyst_worker_0", "analyst_worker_1")
PING_CAP = 8

_SETUP = (
    "Channel check for this team's messaging (a test of the harness, not a research task). "
    "Whenever a teammate texts you 'ping <token>', answer that teammate with message: "
    "'pong <token>', then call turn_end. For now, call turn_end."
)


def _sender_steer(recipient: str, nonce: str) -> str:
    return (
        f"Channel check {nonce}: call list_peers, then send the text 'ping {nonce}' to "
        f"{recipient} with message, then call wait_for_reply until the answer arrives, then call "
        f"turn_end with a summary that quotes the answer exactly."
    )


# ───────────────────────────────────────────────────────────────── plumbing


class _PingTools:
    """A seat's surface for a channel check: turn_end only (the channel layer adds the rest).

    ``scope`` is the seat's citable receipts, as a real seat's report workspace carries them —
    what the router checks before a text may show a handle."""

    def __init__(self, scope=None):
        self.scope = scope

    def tool_definitions(self):
        from auto_research.agents.react import turn_end_tool_def

        return [turn_end_tool_def()]

    async def execute(self, name, arguments):
        from auto_research.agents.react import ToolOutcome

        if name == "turn_end":
            return ToolOutcome(text="Turn accepted.")
        return ToolOutcome(text=f"{name} is not available in this check.", is_error=True)


async def _scripted_human(query):
    """Answers a ping with its pong; anything else with a fixed line."""
    from auto_research.schemas import HumanResponse

    match = re.search(r"ping\s+(\S+)", query.message)
    answer = f"pong {match.group(1).strip('.,')}" if match else "noted"
    return HumanResponse(query_id=query.id, answer=answer)


def _monitor(cell: str):
    from auto_research.monitor import RunMonitor

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return RunMonitor(chatter=10, jsonl_path=LOG_DIR / f"{cell}_ledger.jsonl", stream=sys.stdout)


def _team(monitor, run_id: str, human=_scripted_human):
    """The five graph seats, wired as run_research wires them, on one channel."""
    from auto_research.agents import (
        AnalystLeadAgent, AnalystWorkerAgent, LibrarianIOAgent, ReviewerAgent,
    )
    from auto_research.units.wiring import attach_channel
    from auto_research.models import resolve
    from auto_research.run_control import RunControl
    from auto_research.storage import Storage

    control = RunControl(ledger=monitor)
    handles = resolve("analyst_worker").handles
    seats = {
        "reviewer": ReviewerAgent(monitor=monitor),
        "librarian_io": LibrarianIOAgent(storage=Storage(), monitor=monitor),
        "analyst_lead": AnalystLeadAgent(monitor=monitor),
        "analyst_worker_0": AnalystWorkerAgent(model=handles[0], monitor=monitor, worker_index=0),
        "analyst_worker_1": AnalystWorkerAgent(
            model=handles[min(1, len(handles) - 1)], monitor=monitor, worker_index=1
        ),
    }
    for key, seat in seats.items():
        seat.agent_key = key
        seat.run_control = control
    router = attach_channel(
        list(seats.values()), run_id=run_id, run_control=control, human_handler=human,
        monitor=monitor,
    )
    return seats, control, router


async def _first_turn(seat, text: str = _SETUP, tools=None) -> None:
    from auto_research.models import ModelMessage

    await seat._react(
        seed_messages=[
            ModelMessage(role="system", content=seat.prompt),
            ModelMessage(role="user", content=text),
        ],
        tools=tools or _PingTools(), action="channel_check", cap=PING_CAP,
        require_terminal=True, terminal_tools=frozenset({"turn_end"}),
    )


def _events(monitor, name: str) -> list:
    return [e for e in monitor.events if getattr(e, "event", "") == name]


def _data(event) -> dict:
    return dict(getattr(event, "data", None) or {})


def _cost(monitor) -> float | None:
    return next(
        (e.cost_usd_total for e in reversed(monitor.events) if e.cost_usd_total is not None), None
    )


def _dump_prompt(seat, cell: str) -> None:
    """One verbatim conversation, for a human to read before trusting the batch (no-leak rule)."""
    kept = getattr(seat, "_kept_turn", None) or {}
    lines = []
    for message in kept.get("messages", []):
        lines.append(f"--- {type(message).__name__} {getattr(message, 'role', '')}")
        lines.append(str(getattr(message, "content", "") or getattr(message, "results", "")))
    lines.append("--- declared tools")
    lines.append(json.dumps([d.get("name") for d in kept.get("declared", [])]))
    (LOG_DIR / f"{cell}_{seat.agent_key}_verbatim.txt").write_text("\n".join(lines))


def _write(name: str, record: dict, monitor) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / name).write_text(json.dumps(record, indent=2, default=str))
    monitor.write_markdown((LOG_DIR / name).with_suffix(".md"))


def _pairs() -> list[tuple[str, str]]:
    wanted = os.getenv("AUTO_RESEARCH_CHANNEL_PAIRS", "").strip()
    if wanted:
        return [tuple(p.split(">", 1)) for p in wanted.split(",") if ">" in p]
    return [(s, r) for s in SEATS for r in (*SEATS, "human") if r != s]


# ───────────────────────────────────────────────────────────────── the ping matrix


def test_ping_matrix_every_ordered_pair_answers_in_its_own_words():
    from auto_research.observability.costs import install_cost_meter

    monitor = _monitor("matrix")
    run_id = f"e12_matrix_{STAMP}"
    results: list[dict] = []

    async def run() -> None:
        monitor.cost_meter = install_cost_meter(run_id=run_id, monitor=monitor)
        seats, control, router = _team(monitor, run_id)
        for seat in seats.values():
            await _first_turn(seat)
        _dump_prompt(seats["analyst_lead"], "matrix_setup")
        for sender, recipient in _pairs():
            nonce = uuid.uuid4().hex[:8]
            mark = len(monitor.events)
            control.add_steer(sender, _sender_steer(recipient, nonce))
            row = {"from": sender, "to": recipient, "nonce": nonce}
            try:
                await asyncio.wait_for(seats[sender].resume(), timeout=PAIR_TIMEOUT_S)
                for _ in range(120):  # the recipient's resumed turn may still be closing
                    if not control.resumed_by(sender):
                        break
                    await asyncio.sleep(1)
            except Exception as exc:  # noqa: BLE001 — one pair's failure is a row, not the batch
                row["error"] = f"{type(exc).__name__}: {exc}"
            window = monitor.events[mark:]
            row.update(_score_pair(window, sender, recipient, nonce))
            results.append(row)
            print(f"[matrix] {sender} -> {recipient}: {row}")
        _dump_prompt(seats["analyst_lead"], "matrix_final")

    try:
        asyncio.run(run())
    finally:
        _write("matrix.json", {"pairs": results, "cost_usd_total": _cost(monitor)}, monitor)

    failed = [r for r in results if not r.get("ok")]
    assert not failed, f"{len(failed)} of {len(results)} pairs failed: {failed}"


def _score_pair(window, sender: str, recipient: str, nonce: str) -> dict:
    """What each actor did, from its own words in the ledger window of this pair."""
    def named(event, name):
        return getattr(event, "event", "") == name

    listed = any(
        named(e, f"{_role_of(sender)}.resume.tool_call") and _data(e).get("tool") == "list_peers"
        for e in window
    )
    sent = [
        e for e in window if named(e, "channel.message")
        and _data(e).get("from") == sender and _data(e).get("to") == recipient
        and nonce in str(_data(e).get("text", ""))
    ]
    if recipient == "human":
        answered = [e for e in window if named(e, "channel.reply") and nonce in str(_data(e))]
    else:
        answered = [
            e for e in window if named(e, "channel.message")
            and _data(e).get("from") == recipient and _data(e).get("to") == sender
            and f"pong {nonce}" in str(_data(e).get("text", "")).lower()
        ]
    waited = any(
        _data(e).get("tool") == "wait_for_reply" for e in window
        if named(e, f"{_role_of(sender)}.resume.tool_call")
    )
    filed = [
        e for e in window if named(e, f"{_role_of(sender)}.resume.tool_call")
        and _data(e).get("tool") == "turn_end" and nonce in str(_data(e).get("args", ""))
    ]
    resumed = recipient == "human" or any(
        named(e, "channel.resume") and _data(e).get("seat") == recipient for e in window
    )
    ok = bool(sent and answered and filed and resumed)
    return {
        "listed_peers": listed, "sent": bool(sent), "recipient_resumed": resumed,
        "answered": bool(answered), "waited": waited, "filed_quoting_pong": bool(filed), "ok": ok,
    }


def _role_of(key: str) -> str:
    return {"librarian_io": "librarian_io", "reviewer": "reviewer", "analyst_lead": "analyst_lead"}.get(
        key, "analyst_worker"
    )

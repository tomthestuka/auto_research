"""Live blue cell of the quick channel between seats (E12): the ping matrix.

Activate with:
    pytest tests/test_live_blue_channel.py --live -s
    AUTO_RESEARCH_CHANNEL_PAIRS='analyst_lead>analyst_worker_0,reviewer>human' ...   # a subset

**What production behaviour it shows.** The five graph seats (reviewer, librarian, lead, two workers) and
the run's quick channel wired by production's own run path, as the spawn and ask cells take it: the
launch, the environments prepared, the run's control, and ``graph.runtime.wire_seats`` (each seat wired by
``units.wiring.wire_unit``, the channel's router included, the scripted human as the run's handler), the
run's own teardown. Real configured models in every seat (the configuration pointer applies, so
``AUTO_RESEARCH_SEATS`` does), with the cost meter installed. The human is an in-process scripted
handler, so no Telegram poller runs (two long-pollers on one bot token 409 each other). Every seat first
takes one short turn from a brief (``Unit.run_brief``, the entry every definition shares) and files its
own report through its own real report tools and ``turn_end`` validator, so it has a kept turn. Then for
each ordered pair S->R the sender is steered and resumed: it lists its peers, texts ``ping <nonce>`` to R,
waits, and files with the pong in its own ``turn_end`` summary. R, resumed by the router and never driven
by the test, answers ``pong <nonce>`` in its own ``message``. Each actor's part is asserted from its own
words on the ledger, never from the pipeline reaching a stage (a probe proves capability, not arrival).

What the channel must refuse is frozen deterministically: a text mints no receipt and widens no
citable scope (``tests/invariants/test_receipts.py::test_a_channel_text_mints_no_receipt_and_widens_no_scope``), a
peer's receipt grounds nothing for another unit
(``tests/invariants/test_citation.py::test_a_receipt_the_unit_was_never_handed_grounds_nothing``),
and a seat's ``turn_end`` is held while a peer it resumed still works
(``tests/test_guard_channel.py::test_turn_end_is_held_while_a_resumed_seat_works_then_accepted``). The
role red cells are ``tests/test_live_red_{reviewer,librarian,lead,worker}.py``.

Artifacts (ledger JSONL, transcript, a ``matrix.json`` record, one verbatim prompt dump) go under
``logs/dev/E12/<stamp>_channel_<runtime>/`` and are written before any assertion runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotenv import load_dotenv

from tests import test_live_blue_spawn as spawn_cell

load_dotenv()

pytestmark = pytest.mark.live

STAMP = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
LOG_ROOT = Path(__file__).resolve().parents[1] / "logs" / "dev" / "E12"
PAIR_TIMEOUT_S = float(os.getenv("AUTO_RESEARCH_CHANNEL_PAIR_TIMEOUT_S", "900"))
SEATS = ("reviewer", "librarian_io", "analyst_lead", "analyst_worker_0", "analyst_worker_1")

_SETUP = (
    "Channel check for this team's messaging (a test of the harness, not a research task). "
    "Whenever a teammate texts you 'ping <token>', answer that teammate with message: "
    "'pong <token>', then call turn_end. For now there is no research to do: write the shortest honest "
    "report the report tools accept (it states that this was a channel check and nothing was analysed), "
    "then call turn_end."
)


def _sender_steer(recipient: str, nonce: str) -> str:
    return (
        f"Channel check {nonce}: call list_peers, then send the text 'ping {nonce}' to "
        f"{recipient} with message, then call wait_for_reply until the answer arrives, then call "
        f"turn_end with a summary that quotes the answer exactly."
    )


# ───────────────────────────────────────────────────────────────── plumbing


async def _scripted_human(query):
    """Answers a ping with its pong; anything else with a fixed line."""
    from auto_research.schemas import HumanResponse

    match = re.search(r"ping\s+(\S+)", query.message)
    answer = f"pong {match.group(1).strip('.,')}" if match else "noted"
    return HumanResponse(query_id=query.id, answer=answer)


async def _team_run(run, monitor, body):
    """Run ``await body(seats, control)`` on the five graph seats wired as ``run_research`` wires them
    (``spawn_cell.drive``'s launch, environments, control and teardown; ``wire_seats`` builds every seat
    from the configuration, the scripted human the handler), the run torn down by its own teardown."""
    from auto_research.graph.runtime import RunLaunch, RunSeats, end_run, prepare_run_environments, wire_seats
    from auto_research.observability import install_cost_meter
    from auto_research.provenance.store import install_drift_alert
    from auto_research.run_control import RunControl
    from auto_research.storage import check_database_health

    monitor.cost_meter = install_cost_meter(run_id=run.run_id, monitor=monitor)
    install_drift_alert(monitor)
    launch = RunLaunch(run.run_id, monitor)
    try:
        orch = await launch.start()
        check_database_health()
        settings, env_error = await prepare_run_environments(run.run_id, orch, monitor)
        if env_error is not None:
            raise env_error
        control = RunControl(ledger=monitor)
        launch.hold(control)
        control.register_run_task(asyncio.current_task())
        seats = RunSeats()
        async with contextlib.AsyncExitStack() as setup:
            await wire_seats(seats, run_id=run.run_id, orch=orch, keys=launch.keys, monitor=monitor,
                             run_control=control, sandbox_settings=settings, closing=setup,
                             human_handler=_scripted_human)
            setup.pop_all()  # the run is under way: its own teardown ends it
        try:
            named = {"reviewer": seats.reviewer, "librarian_io": seats.io_agent, "analyst_lead": seats.lead,
                     **{f"analyst_worker_{i}": w for i, w in enumerate(seats.workers)}}
            return await body({k: named[k] for k in SEATS if k in named}, control)
        finally:
            control.register_run_task(None)
            await end_run(control, sandboxes=seats.sandboxes, mcp_client=seats.mcp_client, launch=launch,
                          human_handler=_scripted_human, monitor=monitor, spawner=seats.spawner)
    finally:
        install_drift_alert(None)
        await launch.end()


async def _first_turn(seat) -> None:
    """The seat's setup turn, through production's one entry for a turn from a brief: its own tools,
    report and validators; it files, so it has a kept turn a message can resume."""
    await seat.run_brief(_SETUP, sender="human")


def _data(event) -> dict:
    return dict(getattr(event, "data", None) or {})


def _cost(monitor) -> float | None:
    return next(
        (e.cost_usd_total for e in reversed(monitor.events) if e.cost_usd_total is not None), None
    )


def _dump_prompt(seat, folder: Path, cell: str) -> None:
    """One verbatim conversation, for a human to read before trusting the batch (no-leak rule)."""
    kept = getattr(seat, "_kept_turn", None) or {}
    lines = []
    for message in kept.get("messages", []):
        lines.append(f"--- {type(message).__name__} {getattr(message, 'role', '')}")
        lines.append(str(getattr(message, "content", "") or getattr(message, "results", "")))
    lines.append("--- declared tools")
    lines.append(json.dumps([d.get("name") for d in kept.get("declared", [])]))
    (folder / f"{cell}_{seat.agent_key}_verbatim.txt").write_text("\n".join(lines))


def _pairs() -> list[tuple[str, str]]:
    wanted = os.getenv("AUTO_RESEARCH_CHANNEL_PAIRS", "").strip()
    if wanted:
        return [tuple(p.split(">", 1)) for p in wanted.split(",") if ">" in p]
    return [(s, r) for s in SEATS for r in (*SEATS, "human") if r != s]


# ───────────────────────────────────────────────────────────────── the ping matrix


def test_ping_matrix_every_ordered_pair_answers_in_its_own_words(tmp_path, monkeypatch):
    from auto_research.monitor import RunMonitor

    monkeypatch.setattr(spawn_cell, "LOG_ROOT", LOG_ROOT)  # this cell's artifacts under logs/dev/E12/
    run = spawn_cell.spawn_run(tmp_path, monkeypatch, kind="channel")
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    results: list[dict] = []

    async def body(seats, control) -> None:
        for seat in seats.values():
            await _first_turn(seat)
        _dump_prompt(seats["analyst_lead"], run.folder, "matrix_setup")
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
            row.update(_score_pair(monitor.events[mark:], sender, recipient, nonce))
            results.append(row)
            print(f"[matrix] {sender} -> {recipient}: {row}")
        _dump_prompt(seats["analyst_lead"], run.folder, "matrix_final")

    raised = None
    try:
        asyncio.run(asyncio.wait_for(_team_run(run, monitor, body), timeout=7200))
    except Exception as exc:  # noqa: BLE001 — recorded, then judged below
        raised = exc
    finally:
        (run.folder / "matrix.json").write_text(json.dumps(
            {"pairs": results, "cost_usd_total": _cost(monitor), "raised": repr(raised) if raised else None},
            indent=2, default=str))
        spawn_cell.keep_artifacts(run, monitor=monitor, report=None,
                                  record={"run_id": run.run_id, "cost_usd": _cost(monitor)})

    if raised is not None:
        raise raised
    failed = [r for r in results if not r.get("ok")]
    assert not failed, f"{len(failed)} of {len(results)} pairs failed: {failed}"


def _score_pair(window, sender: str, recipient: str, nonce: str) -> dict:
    """What each actor did, from its own words in the ledger window of this pair."""
    def named(event, name):
        return getattr(event, "event", "") == name

    def called(tool: str):
        return [e for e in window if getattr(e, "actor", None) == sender
                and getattr(e, "event", "").endswith(".tool_call") and _data(e).get("tool") == tool]

    listed = bool(called("list_peers"))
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
    waited = bool(called("wait_for_reply"))
    filed = [e for e in called("turn_end") if nonce in str(_data(e).get("args", ""))]
    resumed = recipient == "human" or any(
        named(e, "channel.resume") and _data(e).get("seat") == recipient for e in window
    )
    ok = bool(sent and answered and filed and resumed)
    return {
        "listed_peers": listed, "sent": bool(sent), "recipient_resumed": resumed,
        "answered": bool(answered), "waited": waited, "filed_quoting_pong": bool(filed), "ok": ok,
    }

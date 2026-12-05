"""Replay the compactor (B5b; record layout B5c) on real run ledgers.

Every ledger read is bounded at the point (``Point.until``, ``at_point``): the record never names a
later row (the B5c leak fix: the chain states were read over the whole ledger, and a record named a
later commit).

    python scripts/compaction_replay.py                   # phase A (code alone) and phase C
    python scripts/compaction_replay.py --preview DIR     # preview records, recorded fork answers
    python scripts/compaction_replay.py --plan            # the billing plan: dry-run estimates
    python scripts/compaction_replay.py --live CAP        # the billing test (only on the user's go)

The billing test reserves every call's estimate on ONE spend ledger
(``logs/dev/compaction-billing-spend.jsonl``), shared by every process and read at each
reservation under a lock: paid calls, failed calls at their estimate and calls left in flight by a
stopped process at their estimate all count against the cap, and a call that would pass it is
refused before it is sent.

Outputs under ``logs/dev/compaction-replay-<date>/``: ``sizes.md``, ``costs.md``, ``billing_plan.md``,
``forks/``, ``run.jsonl``.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from auto_research.agents import compaction, history  # noqa: E402
from auto_research.harness import context  # noqa: E402
from auto_research.models import ModelMessage, ModelResponse, ToolResultMessage  # noqa: E402

LEDGERS = Path("/data/fzhou/ar_runtime/test_runtime/ledgers")
RUNS = ["polevo-20261105", "faraday-refs-20261026", "32814459eaa5f38a748ae2b879da0569"]
SEAT_ROLE = {"reviewer": "reviewer", "analyst_lead": "analyst_lead",
             "analyst_worker_0": "analyst_worker", "analyst_worker_1": "analyst_worker",
             "librarian_io": "librarian_io"}
#: Output tokens assumed for a fork when estimating its cost (thinking included).
FORK_OUTPUT_ESTIMATE = 10_000
PREVIEW_DIR = ROOT / "logs" / "dev" / "compaction-preview"
OUT = ROOT / "logs" / "dev" / f"compaction-replay-{dt.date.today().isoformat()}"


# ── the ledger ─────────────────────────────────────────────────────────────────────────────────


def rows_of(path: Path) -> list[dict]:
    out = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def seat_models(rows: list[dict]) -> dict[str, str]:
    models: dict[str, str] = {}
    for r in rows:
        model = (r.get("data") or {}).get("model")
        if r.get("actor") in SEAT_ROLE and model:
            models.setdefault(r["actor"], model)
    return models


def call_meta(rows: list[dict], actor: str) -> dict[str, list[dict]]:
    """Per turn, each recorded model call in order: its time and its usage."""
    out: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r.get("actor") != actor:
            continue
        part = (r.get("data") or {}).get("history") or {}
        if part.get("part") != "model":
            continue
        response = json.loads(part["response_json"])
        usage = response.get("usage") or {}
        out[part["turn"]].append({
            "at": r.get("created_at"), "sequence": r.get("sequence"),
            "prompt": sum(int(usage.get(k) or 0) for k in
                          ("input_tokens", "cache_read_tokens", "cache_write_tokens")),
            "usage": usage, "in_history": part.get("in_history", True),
            "server_compaction": any(isinstance(p, dict) and p.get("type") == "compaction"
                                     for p in response.get("provider_parts") or ()),
        })
    return out


def rewrite_calls(rows: list[dict], actor: str) -> dict[str, list[int]]:
    """Per turn, the index of the last model call before each of the run's own compactions (a
    segment boundary or a coding-span cut recorded as a rewrite part)."""
    out: dict[str, list[int]] = defaultdict(list)
    count: dict[str, int] = defaultdict(int)
    for r in rows:
        part = (r.get("data") or {}).get("history") or {}
        if r.get("actor") != actor and not (actor == "analyst_lead" and part.get("op") == "coding_span"):
            continue
        if part.get("part") == "model":
            count[part["turn"]] += 1
        elif part.get("part") == "rewrite" and part.get("op") in ("compact", "coding_span"):
            out[part["turn"]].append(count[part["turn"]] - 1)
    return out


def turn_start_sequences(rows: list[dict], actor: str) -> dict[str, int]:
    """Each of the actor's turns: the ledger sequence of its turn start."""
    out: dict[str, int] = {}
    for r in rows:
        part = (r.get("data") or {}).get("history") or {}
        if r.get("actor") == actor and part.get("part") == "turn_start":
            out[part["turn"]] = int(r.get("sequence") or 0)
    return out


def _seconds(a: str, b: str) -> float:
    fa = dt.datetime.fromisoformat(a.replace("Z", "+00:00"))
    fb = dt.datetime.fromisoformat(b.replace("Z", "+00:00"))
    return (fb - fa).total_seconds()


# ── the seat as a production role ──────────────────────────────────────────────────────────────


def replay_role(run: str, actor: str, model_name: str, rows: list[dict], events: list[dict]):
    """A production role object for ``actor`` (its class, the seat's configured member, the run's
    receipt store, its exchange with the human read from the ledger); its ledger lines go to
    ``events``."""
    from auto_research.agents.roles import (
        AnalystAgent,
        AnalystAgent,
        LibrarianIOAgent,
        ReviewerAgent,
    )
    from auto_research.models import resolve
    from auto_research.provenance.store import ReceiptStore

    role_key = SEAT_ROLE[actor]
    group = resolve(role_key)
    handle = next((h for h in group.handles if h.config.model == model_name), group.handles[0])
    cls = {"reviewer": ReviewerAgent, "analyst_lead": AnalystAgent,
           "analyst_worker": AnalystAgent, "librarian_io": LibrarianIOAgent}[role_key]
    role = cls(model=handle, prompt="(replay)", monitor=None)
    role.agent_key = actor
    store_dir = LEDGERS / run / "receipts"
    try:
        role.receipts = ReceiptStore(store_dir) if store_dir.is_dir() else None
    except Exception:  # noqa: BLE001 — an older run's store no longer validates: read it raw
        role.receipts = _RawStore(store_dir / "receipts.jsonl")
        role._grounds = role.receipts.grounds
    path = LEDGERS / run / "monitor.jsonl"
    # Every ledger read is bounded at the point (`at_point`): the leak fixed in B5c, where the
    # chain states were read over the whole ledger and a record named a later commit.
    role._ledger_source = path
    role._ledger_until = None
    role._human_exchange = []
    if role_key == "analyst_lead":
        role._earlier_chain = []
    # Where the seat's report copies would be (the record's resume line names the folder).
    role.report_dir = LEDGERS.parent / "runs" / run / actor

    async def record(event: str, *, level: int, summary: str, data: Any = None) -> None:
        events.append({"event": event, "level": level, "summary": summary, "data": data or {}})

    role._record = record
    return role, handle


class _RawStore:
    """An older run's receipt ledger read as plain JSON (its rows predate today's schema): which
    handles exist, each one's kind, producer and source hash."""

    def __init__(self, path: Path) -> None:
        from types import SimpleNamespace

        self._rows: dict[str, Any] = {}
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("handle"):
                    self._rows[row["handle"]] = SimpleNamespace(**{k: row.get(k) for k in (
                        "handle", "kind", "produced_by", "source_sha256", "call_id", "failed",
                        "flags")})

    def get(self, handle: str):
        return self._rows.get(handle)

    def receipts(self, kind: str | None = None):
        return [r for r in self._rows.values() if kind is None or r.kind == kind]

    def grounds(self, handle: str) -> bool:
        r = self._rows.get(handle)
        return bool(r and not r.failed and (r.kind in ("paper", "commit")
                                            or str(r.produced_by or "").startswith("research_toolkit.")))


class Stopped(context.CompactionStopped):
    """The spend ledger refused a call: it would pass the all-inclusive cap (propagates through the
    production compaction, so the point is logged as skipped)."""


class SpendLedger:
    """The billing test's one ledger of spend, shared by every process (B5c): a JSONL file read at
    each reservation under an exclusive lock. Before a call, ``reserve`` adds its estimate to what
    the file already holds — every call paid, every call that failed (at its estimate), and every
    call still in flight or left in flight by a stopped process (at its estimate) — and refuses it
    past the cap; after the call, ``settle`` records what it cost. Nothing is subtracted across
    attempts by hand: the file is the bill."""

    def __init__(self, path: Path, cap: float) -> None:
        self.path = path
        self.cap = cap
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)

    def _entries(self) -> list[dict]:
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def total(self) -> tuple[float, float, float]:
        """``(paid, estimated for failed calls, estimated for calls in flight)`` in USD."""
        starts = {e["id"]: e for e in self._entries() if e.get("kind") == "start"}
        paid = failed = 0.0
        for e in self._entries():
            if e.get("kind") == "paid":
                paid += float(e.get("usd") or 0)
                starts.pop(e["id"], None)
            elif e.get("kind") == "error":
                failed += float(starts.pop(e["id"], {}).get("estimate") or 0)
        return paid, failed, sum(float(e.get("estimate") or 0) for e in starts.values())

    def _append(self, entry: dict) -> None:
        import fcntl

        with self.path.open("a", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.write(json.dumps(entry, default=str) + "\n")
            handle.flush()
            fcntl.flock(handle, fcntl.LOCK_UN)

    def reserve(self, point: str, model: str, estimate: float) -> str:
        """Reserve one call's estimate under the cap, or raise :class:`Stopped`."""
        import fcntl
        import os
        import uuid

        call_id = uuid.uuid4().hex[:12]
        with self.path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            paid, failed, flight = self.total()
            spent = paid + failed + flight
            if spent + estimate > self.cap:
                fcntl.flock(handle, fcntl.LOCK_UN)
                raise Stopped(f"{point}: ${spent:.2f} spent or held + ${estimate:.2f} estimated "
                              f"passes the cap ${self.cap:.2f}")
            handle.write(json.dumps({"kind": "start", "id": call_id, "point": point, "model": model,
                                     "estimate": round(estimate, 4), "pid": os.getpid(),
                                     "at": dt.datetime.now().isoformat()}) + "\n")
            handle.flush()
            fcntl.flock(handle, fcntl.LOCK_UN)
        return call_id

    def settle(self, call_id: str, **entry) -> None:
        self._append({"kind": "paid", "id": call_id, **entry})

    def failed(self, call_id: str, error: str) -> None:
        self._append({"kind": "error", "id": call_id, "error": error[:400]})


#: The billing test's spend ledger (one file for every attempt and process).
SPEND = ROOT / "logs" / "dev" / "compaction-billing-spend.jsonl"


def max_output(role) -> int:
    """The member's output limit: its ``max_tokens`` / ``max_output_tokens`` parameter, else the
    price map's ``max_output_tokens``, else 128,000."""
    from auto_research.observability import prices

    config = role.model.config
    params = dict(config.parameters or {})
    value = params.get("max_tokens") or params.get("max_output_tokens")
    if value:
        return int(value)
    table = prices.litellm().model_cost
    for key in prices.map_keys(config.provider, config.model):
        found = (table.get(key) or {}).get("max_output_tokens")
        if found:
            return int(found)
    return 128_000


def tokens_of(messages) -> int:
    return round(sum(len(json.dumps(history.encode_message(m), default=str)) for m in messages)
                 / context.CHARS_PER_TOKEN)


def priced(role, **counts: int) -> float:
    """litellm's price of one call of the role's member with these token counts."""
    from auto_research.models.types import ModelUsage
    from auto_research.observability.costs import cost_for_call

    config = role.model.config
    return cost_for_call(config.name, config, ModelUsage(**counts)).total_cost_usd


def reservation(role, tokens: int) -> float:
    """What one call reserves on the spend ledger: its input written cold to the cache or read
    fresh, whichever litellm prices higher, and the member's whole output limit — the most the
    call can cost, so a call in flight at a stop is held at it."""
    out = max_output(role)
    return max(priced(role, cache_write_tokens=tokens, output_tokens=out),
               priced(role, input_tokens=tokens, output_tokens=out))


def expected(role, tokens: int) -> float:
    """What one cold call is likely to cost: its input written to the cache (Anthropic; fresh
    input elsewhere) and the output allowance (:data:`FORK_OUTPUT_ESTIMATE`)."""
    if role.model.config.provider == "anthropic":
        return priced(role, cache_write_tokens=tokens, output_tokens=FORK_OUTPUT_ESTIMATE)
    return priced(role, input_tokens=tokens, output_tokens=FORK_OUTPUT_ESTIMATE)


def replay_host(role, *, live: bool, bill: list, point_id: str, ledger: SpendLedger | None = None,
                floor_tokens: int = 0):
    """The role's production context host. Live, its fork and its open link's fork each reserve
    their estimate on the spend ledger before the call (refused past the cap) and settle what the
    call cost; on a thinking signature the API will not take (another account's), a call is sent
    once more with the earlier reasoning left out (recorded)."""
    from dataclasses import replace

    from auto_research.observability.costs import cost_for_call

    host = compaction.context_host(role)
    if not live:
        return replace(host, fork=None, link_fork=None)
    model = role.model.config.model

    async def paid(call, messages, label):
        sent = list(messages)
        for attempt in (1, 2):
            # Every call reserves its worst case: cold input, the member's whole output limit.
            floor = floor_tokens if label.startswith("fork") else 0
            estimate = reservation(role, max(floor, tokens_of(sent)))
            call_id = ledger.reserve(point_id, model, estimate)
            try:
                response = await call(sent)
            except Exception as exc:  # noqa: BLE001 — recorded at its estimate, then retried once
                text = str(exc)
                ledger.failed(call_id, text)
                bill.append({"point": point_id, "model": model, "error": text[:400], "call": label})
                if attempt == 1 and ("signature" in text or "encrypted" in text or "reasoning" in text):
                    sent = _without_reasoning(sent)
                    continue
                raise
            usage = response.usage
            cost = cost_for_call(role.model.role, role.model.config, usage) if usage else None
            usd = round(cost.total_cost_usd, 4) if cost else estimate
            ledger.settle(call_id, usd=usd, usage=usage.model_dump() if usage else None)
            bill.append({"point": point_id, "model": model, "provider": role.model.config.provider,
                         "usage": usage.model_dump() if usage else None, "usd": usd,
                         "estimate": round(estimate, 4), "call": label,
                         "reasoning_left_out": sent is not messages})
            return response

    async def fork(messages, definitions, feedback, guide=""):
        return await paid(lambda sent: compaction.fork_call(role, sent, definitions, feedback,
                                                            guide=guide), messages,
                          "fork" + (" retry" if feedback else ""))

    async def link_fork(messages, definitions, link):
        # The production function builds the link's conversation and asks the role's model; that
        # one call goes through the ledger, by a metered stand-in for the role's model handle.
        real = role.model

        class Metered:
            role, config, provider = real.role, real.config, real.provider

            async def call(self, asked, **kwargs):
                return await paid(lambda sent: real.call(sent, **kwargs), asked, "open link")

        role.model = Metered()
        try:
            return await compaction.open_link_record(role, messages, definitions, link)
        finally:
            role.model = real

    return replace(host, fork=fork, link_fork=link_fork)


def _without_reasoning(messages):
    out = []
    for m in context.strip_thinking(messages):
        if isinstance(m, ModelResponse):
            m = m.model_copy(update={"provider_parts": [
                p for p in m.provider_parts if not (isinstance(p, dict) and p.get("type") == "reasoning")]})
        out.append(m)
    return out


# ── the points ─────────────────────────────────────────────────────────────────────────────────


@dataclass
class Point:
    run: str
    actor: str
    kind: str          # "turn boundary" | "in turn"
    reason: str        # what fired or happened there
    turn: str
    call: int | None   # the call whose input is the live conversation (in turn)
    messages: list = field(default_factory=list)
    definitions: list = field(default_factory=list)
    task_receipt: str | None = None
    measured: int = 0   # the prompt the run's own call reported (tokens), media included
    until: int | None = None  # the last ledger row the point may read (B5c: the leak bound)

    @property
    def id(self) -> str:
        where = "tb" if self.kind == "turn boundary" else f"c{self.call}"
        return f"{self.run[:12]}.{self.actor}.{self.turn[-8:]}.{where}"


def points_for(run: str, rows: list[dict], window_of) -> list[Point]:
    path = LEDGERS / run / "monitor.jsonl"
    out: list[Point] = []
    for actor in SEAT_ROLE:
        try:
            turns = history.turns_for(path, actor)
        except Exception as exc:  # noqa: BLE001 — a ledger that does not rebuild is reported
            print(f"[{run}] {actor}: no rebuild ({exc!r})")
            continue
        if not turns:
            continue
        meta = call_meta(rows, actor)
        rewrites = rewrite_calls(rows, actor)
        ordered = list(turns.values())
        starts = turn_start_sequences(rows, actor)
        for i, turn in enumerate(ordered):
            calls = [c for c in turn.calls]
            info = meta.get(turn.id, [])
            if i < len(ordered) - 1 and calls:
                following = starts.get(ordered[i + 1].id)
                out.append(Point(run, actor, "turn boundary", "turn boundary", turn.id, None,
                                 messages=list(turn.messages),
                                 definitions=list(calls[-1].tools or []),
                                 task_receipt=turn.task_receipt,
                                 measured=info[-1]["prompt"] if info else 0,
                                 until=following - 1 if following else None))
            if not calls:
                continue
            window = window_of(actor)
            chosen: dict[int, str] = {}
            # Where a compaction happened: the call that carried the provider's, or the peak.
            for k, m in enumerate(info[:len(calls)]):
                if m["server_compaction"]:
                    chosen[k] = "provider compaction happened here"
            for k in range(1, min(len(info), len(calls))):
                gap = _seconds(info[k - 1]["at"], info[k]["at"])
                if gap > 300 and info[k - 1]["prompt"] >= 20_000:
                    chosen.setdefault(k, f"cold cache: {gap:.0f} s idle")
                line = window - 20_000 - 13_000 if window else None
                if line and info[k]["prompt"] >= line:
                    chosen.setdefault(k, "forced: past the window line")
            for k in rewrites.get(turn.id, []):
                if 0 <= k < len(calls):
                    chosen.setdefault(k, "the run's own compaction followed this call")
            peak = max(range(min(len(info), len(calls))), key=lambda k: info[k]["prompt"], default=None)
            if peak is not None:
                chosen.setdefault(peak, f"peak prompt {info[peak]['prompt']:,} tokens")
            for k, why in sorted(chosen.items()):
                if not any(isinstance(m, ModelResponse) for m in calls[k].messages):
                    continue
                out.append(Point(run, actor, "in turn", why, turn.id, k,
                                 messages=list(calls[k].messages),
                                 definitions=list(calls[k].tools or []),
                                 task_receipt=turn.task_receipt,
                                 measured=info[k]["prompt"] if k < len(info) else 0,
                                 # The call's request went out before its model row was written.
                                 until=info[k]["sequence"] - 1 if k < len(info) else None))
    return out


# ── one compaction ─────────────────────────────────────────────────────────────────────────────


def _flat(text: str) -> str:
    return " ".join(str(text).split())


def at_point(point: Point, role) -> None:
    """The role as it stood at ``point``: every ledger read bounded at the point's last row (its
    exchange with the human, the lead's chain lines of earlier cycles, its timeline and links)."""
    path = LEDGERS / point.run / "monitor.jsonl"
    role._ledger_until = point.until
    role._human_exchange = history.human_exchange(path, point.actor, until=point.until)
    if SEAT_ROLE[point.actor] == "analyst_lead":
        role._earlier_chain = history.chain_states(path, point.actor, until=point.until)


async def compact_point(point: Point, role, host, trace=None) -> context.Compaction:
    at_point(point, role)
    messages = context._complete(point.messages)
    task_index = context._task_of(host, messages, None)
    keep_task = point.kind != "turn boundary"
    return await context.compact(host, messages, task_index=task_index,
                                 definitions=point.definitions, reason=point.reason, number=1,
                                 keep_task=keep_task, task_receipt=point.task_receipt,
                                 use_fork=host.fork is not None, trace=trace)


def survival(point: Point, role, text: str) -> dict[str, Any]:
    """By code: what the researched losses needed, found in the compaction record."""
    human = [t for d, t in role._human_exchange]
    peers = [str(m.content) for m in point.messages
             if isinstance(m, ModelMessage) and compaction.peer_text(m)]
    calls: dict[str, Any] = {}
    to_coder, gate, failures = [], [], []
    for m in point.messages:
        if isinstance(m, ModelResponse):
            calls = {c.id: c for c in m.tool_calls}
            for c in m.tool_calls:
                if c.name == "message" and (c.arguments or {}).get("to") == "coder":
                    to_coder.append(str((c.arguments or {}).get("text") or ""))
        elif isinstance(m, ToolResultMessage):
            for p in m.results:
                if p.name in ("submit_for_review", "respond_to_review"):
                    gate.append(p.content)
                if p.is_error:
                    failures.append(p)
    task_index = context._task_of(compaction.context_host(role), point.messages, None)
    task = str(point.messages[task_index].content) if task_index is not None else ""

    flat = _flat(text)

    def found(items):
        items = [_flat(i) for i in items if i and i.strip()]
        return f"{sum(1 for i in items if i[:2000] in flat)}/{len(items)}"

    last_failure = failures[-1].content if failures else ""
    return {
        "human_words": found(human), "peer_texts": found(peers), "texts_to_coder": found(to_coder),
        "gate_and_review_results": found(gate),
        "task_restated": (_flat(task)[:2000] in flat) if point.kind == "turn boundary" else "kept as itself",
        "latest_failure_whole": (_flat(last_failure)[:2000] in flat) if last_failure else None,
    }


# ── the run ────────────────────────────────────────────────────────────────────────────────────


#: The billing test's points (B5c plan): every seat type, the lead's two layout points (c46, c48;
#: c46 holds an open coding link, link 3 of the lead's second cycle) and the largest worker context
#: (1.6M tokens, past its window). `plan_points` adds a lead point with an open link when none of
#: these holds one.
BILLING_POINTS = [
    "polevo-20261.analyst_lead.97fe2ef0.c46",       # lead, in turn (layout pair)
    "faraday-refs.analyst_lead.52111a8f.c48",       # lead, in turn (layout pair)
    "polevo-20261.analyst_worker_1.088077f9.tb",    # worker, turn boundary
    "faraday-refs.analyst_worker_0.98016f38.c2",    # worker, 1.6M tokens (fork reads stubs)
    "faraday-refs.librarian_io.80c7ff80.c1",        # librarian, PDFs (digests)
    "polevo-20261.reviewer.8985d7c8.c18",           # reviewer
]
PREVIEW_POINTS = [p for p in BILLING_POINTS if p != "faraday-refs.analyst_worker_0.98016f38.c2"]
NEW_PROMPT = "[written by the fork under the new prompt]"


def open_links_at(point: Point, role) -> list[dict]:
    """The coding links open at ``point`` (read from the ledger up to it)."""
    at_point(point, role)
    return [k for k in compaction.seat_links(role) if k.get("status") == "open"]


def estimate_point(point: Point, role) -> dict[str, Any]:
    """A point's dry-run estimate from the price table: the fork over the conversation it reads
    (the oversize outputs stubbed to fit, as production does), and for each open coding link the
    fork over that link's conversation."""
    from auto_research.observability.costs import context_window_for

    host = compaction.context_host(role)
    messages = context._complete(point.messages)
    line = context._forced_line(host, role.model.config, context_window_for(role.model.config))
    view, replaced = context.fork_view(host, messages, point.definitions, line)
    # The prompt the run itself measured holds what the replay cannot count (media, the
    # provider's own tokenisation): it floors the estimate, up to the line the fork reads within.
    tokens = max(tokens_of(view), min(point.measured, line or point.measured))
    calls = [{"call": "fork", "tokens": tokens, "usd": round(expected(role, tokens), 4),
              "reserve": round(reservation(role, tokens), 4), "stubbed": replaced}]
    for link in open_links_at(point, role):
        start = compaction._link_start(role, messages, link)
        if start is not None:
            span = tokens_of(messages[start:])
            calls.append({"call": f"open link L{link.get('link')} (from message {start})",
                          "tokens": span, "usd": round(expected(role, span), 4),
                          "reserve": round(reservation(role, span), 4)})
    # Each call may be asked once more (an incomplete answer); the ledger reserves that too.
    return {"point": point.id, "seat": point.actor, "model": role.model.config.model,
            "kind": point.kind, "calls": calls, "usd": round(sum(c["usd"] for c in calls), 4),
            "reserve": round(sum(c["reserve"] for c in calls), 4),
            "worst": round(2 * sum(c["reserve"] for c in calls), 4)}


def recorded_sections() -> dict[str, dict]:
    """Per point, the fork's last structured answer the B5b replay recorded (no model call)."""
    out: dict[str, dict] = {}
    for folder in sorted(OUT.parent.glob("compaction-replay-2026-11-19*")):
        path = folder / "run.jsonl"
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            parsed = [a["parsed"] for a in r.get("attempts") or () if a.get("parsed")]
            if r.get("phase") == "B" and parsed and (r["point"] not in out or folder.name.endswith("-19")):
                out[r["point"]] = parsed[-1]
    return out


def preview_host(role, sections: dict | None):
    """The production host with the fork answered from a recorded answer, mapped onto today's
    schema: the standing sections as recorded, ``needed`` from the recorded ``keep_whole``, and the
    trajectory (and an open link's record) marked as the new prompt's to write."""
    from dataclasses import replace

    host = compaction.context_host(role)

    async def fork(messages, definitions, feedback, guide=""):
        mapped = {"analysis": "", **{k: sections.get(k) or "None" for k in context.PROGRESS_SECTIONS},
                  "trajectory": NEW_PROMPT, "needed": list(sections.get("keep_whole") or ()),
                  "paper_digests": list(sections.get("paper_digests") or ())}
        return ModelResponse(stop="end_turn", parsed=mapped)

    async def link_fork(messages, definitions, link):
        return NEW_PROMPT

    return replace(host, fork=fork if sections else None, link_fork=link_fork)


async def main(mode: str, cap: float | None) -> None:
    from auto_research import env
    from auto_research.observability.costs import context_window_for

    env.load_dotenv(env._ENV_FILE, override=False)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "forks").mkdir(exist_ok=True)
    journal = (OUT / "run.jsonl").open("a", encoding="utf-8")

    def log(entry: dict) -> None:
        journal.write(json.dumps(entry, default=str) + "\n")
        journal.flush()

    all_points: list[tuple[Point, Any, Any, int | None]] = []
    rows_by_run: dict[str, list[dict]] = {}
    for run in RUNS:
        rows = rows_by_run[run] = rows_of(LEDGERS / run / "monitor.jsonl")
        models = seat_models(rows)
        events: list[dict] = []
        roles = {}
        for actor, model in models.items():
            roles[actor] = replay_role(run, actor, model, rows, events)

        def window_of(actor: str) -> int | None:
            return context_window_for(roles[actor][1].config) if actor in roles else None

        for point in points_for(run, rows, window_of):
            if point.actor not in roles:
                continue
            role, handle = roles[point.actor]
            all_points.append((point, role, handle, window_of(point.actor)))
        print(f"[{run}] {sum(1 for p in all_points if p[0].run == run)} points")
    by_id = {p.id: (p, r, h, w) for p, r, h, w in all_points}

    if mode == "plan":
        await write_plan(all_points, by_id, cap)
        return
    if mode == "preview":
        await write_previews(by_id)
        return

    # Phase A: code alone, every point.
    sizes: list[dict] = []
    for point, role, handle, window in all_points:
        host = replay_host(role, live=False, bill=[], point_id=point.id)
        result = await compact_point(point, role, host)
        entry = {"phase": "A", "point": point.id, "run": point.run, "seat": point.actor,
                 "model": handle.config.model, "kind": point.kind, "reason": point.reason,
                 "window": window, "measured_prompt": point.measured,
                 "before": result.before, "after": result.after,
                 "survival": survival(point, role, result.text)}
        sizes.append(entry)
        log(entry)

    # Phase B (the billing test, only on the user's go): the plan's points, every call reserved on
    # the one spend ledger under the all-inclusive cap.
    bill: list[dict] = []
    forks: list[dict] = []
    skipped: list[dict] = []
    if mode == "live":
        ledger = SpendLedger(SPEND, cap)
        for pid in plan_points(all_points):
            point, role, handle, window = by_id[pid]
            line = context._forced_line(compaction.context_host(role), handle.config, window)
            host = replay_host(role, live=True, bill=bill, point_id=point.id, ledger=ledger,
                               floor_tokens=min(point.measured, line or point.measured))
            try:
                result = await compact_point(point, role, host)
            except Stopped as exc:
                skipped.append({"point": point.id, "why": str(exc)})
                log({"phase": "B", "point": point.id, "stopped": str(exc)})
                break
            except Exception as exc:  # noqa: BLE001 — a point that faults is recorded, the rest run
                log({"phase": "B", "point": point.id, "error": repr(exc)})
                continue
            paid = sum(b.get("usd") or 0 for b in bill if b["point"] == point.id and "error" not in b)
            record = {"phase": "B", "point": point.id, "run": point.run, "seat": point.actor,
                      "model": handle.config.model, "kind": point.kind, "reason": point.reason,
                      "paid_usd": round(paid, 4), "mode": result.mode, "problems": result.problems,
                      "notes": result.notes, "fork_input": result.fork_input, "window": window,
                      "before": result.before, "after": result.after,
                      "survival": survival(point, role, result.text), "attempts": result.attempts}
            forks.append(record)
            log(record)
            (OUT / "forks" / f"{point.id}.json").write_text(json.dumps(
                {**record, "sections": result.sections, "text": result.text}, indent=1,
                default=str), encoding="utf-8")
            (OUT / "forks" / f"{point.id}.txt").write_text(result.text, encoding="utf-8")
            print(f"fork {point.id}: {result.mode}, ${paid:.3f}")
        paid_total, failed_total, flight_total = ledger.total()
        log({"phase": "B", "ledger": str(SPEND), "paid": paid_total, "failed_estimated": failed_total,
             "in_flight_estimated": flight_total, "skipped": skipped})

    paid_by_runs = {run: run_compaction_costs(run, rows_by_run[run]) for run in RUNS}
    log({"phase": "C", "runs": paid_by_runs})
    write_sizes(sizes)
    write_costs(bill, forks, skipped, paid_by_runs, sizes)
    journal.close()


def plan_points(all_points) -> list[str]:
    """The billing test's points: :data:`BILLING_POINTS` and the cheapest lead point with an open
    coding link."""
    chosen = [p for p in BILLING_POINTS]
    by_id = {p.id: (p, r) for p, r, _h, _w in all_points}

    def has_open_link(point, role) -> bool:
        messages = context._complete(point.messages)
        return any(compaction._link_start(role, messages, link) is not None
                   for link in open_links_at(point, role))

    if any(has_open_link(*by_id[pid]) for pid in chosen if pid in by_id):
        return chosen
    open_points = [(point.measured, point.id) for point, role, handle, window in all_points
                   if SEAT_ROLE[point.actor] == "analyst_lead" and point.kind == "in turn"
                   and has_open_link(point, role)]
    if open_points:
        chosen.append(min(open_points)[1])
    return chosen


async def write_plan(all_points, by_id, cap: float | None) -> None:
    """The billing test plan (no model call): each point's dry-run estimate from the price table,
    what the spend ledger reserves for it, the totals, and the all-inclusive cap it enforces."""
    import math

    rows = [estimate_point(by_id[pid][0], by_id[pid][1]) for pid in plan_points(all_points)]
    total = sum(r["usd"] for r in rows)
    reserve = sum(r["reserve"] for r in rows)
    worst = sum(r["worst"] for r in rows)
    lines = ["# Compaction billing test — plan (dry run, no model call)", "",
             "Expected: each call's input at the cache-write rate (a cold replay writes the cache) "
             f"plus {FORK_OUTPUT_ESTIMATE:,} output tokens. Reserved: what the spend ledger holds "
             "for a call before it is sent, its input cold and the member's whole output limit "
             "(`max_tokens`, else the price map's) — the most it can cost. A conversation past the "
             "seat's forced line is read with its largest outputs stubbed, as production does; the "
             "prompt the run measured floors the fork's input. An open link's fork is priced cold "
             "(its conversation is not the cached prefix).", "",
             "| point | seat | model | kind | calls (tokens: expected $ / reserved $) | expected $ | "
             "reserved $ | every call retried $ |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        calls = "; ".join(f"{c['call']} {c['tokens']:,} tok: ${c['usd']:.2f} / ${c['reserve']:.2f}"
                          + (f" ({c['stubbed']} outputs stubbed)" if c.get("stubbed") else "")
                          for c in r["calls"])
        lines.append(f"| {r['point']} | {r['seat']} | {r['model']} | {r['kind']} | {calls} | "
                     f"{r['usd']:.2f} | {r['reserve']:.2f} | {r['worst']:.2f} |")
    paid, failed, flight = SpendLedger(SPEND, cap or 0).total() if SPEND.is_file() else (0, 0, 0)
    proposed = cap if cap is not None else math.ceil(worst)
    lines += ["", f"**Expected: ${total:.2f}.** Reserved, one call each: ${reserve:.2f}; every call "
              f"retried: ${worst:.2f}.", "",
              f"Spend ledger `{SPEND}`: ${paid:.2f} paid, ${failed:.2f} failed calls at their "
              f"reservation, ${flight:.2f} in flight at a stop (at their reservation).",
              f"Proposed cap: ${proposed:.2f} (every call retried, at its reservation), all-inclusive: "
              "every attempt, every process, and every call left in flight at a stop count against it "
              "at their reservation until settled; a call whose reservation would pass the cap is "
              "refused before it is sent, and the point is logged as skipped. Run: `python "
              f"scripts/compaction_replay.py --live {proposed:.0f}`."]
    out = OUT / "billing_plan.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out.read_text())


async def write_previews(by_id) -> None:
    """Preview records in today's layout from the recorded fork answers (no model call), beside
    each point's current-layout record and the path of its before-context slices."""
    folder = PREVIEW_DIR
    folder.mkdir(parents=True, exist_ok=True)
    answers = recorded_sections()
    slices = ROOT / "logs" / "dev" / "compaction-audit-2026-11-19-slices" / "slices"
    index = ["# Preview records (B5c layout) from recorded fork answers", "",
             "| point | new layout | chars | current layout | chars | before-context |",
             "|---|---|---|---|---|---|"]
    for pid in PREVIEW_POINTS:
        point, role, handle, window = by_id[pid]
        host = preview_host(role, answers.get(pid))
        result = await compact_point(point, role, host)
        new = folder / f"{pid}.new.txt"
        new.write_text(result.text, encoding="utf-8")
        current = slices / pid / "after.txt"
        cur_copy = folder / f"{pid}.current.txt"
        cur_text = current.read_text(encoding="utf-8") if current.is_file() else ""
        cur_copy.write_text(cur_text, encoding="utf-8")
        (folder / f"{pid}.guide.txt").write_text(result.guide, encoding="utf-8")
        index.append(f"| {pid} | {new.name} | {len(result.text):,} | {cur_copy.name} | "
                     f"{len(cur_text):,} | {slices / pid} |")
        print(f"{pid}: new {len(result.text):,} chars ({result.mode}), current {len(cur_text):,}")
    (folder / "INDEX.md").write_text("\n".join(index) + "\n", encoding="utf-8")


def run_compaction_costs(run: str, rows: list[dict]) -> dict[str, Any]:
    """What a run paid around its compactions: the summariser roles' calls, the calls carrying a
    provider compaction, and the cache writes of each seat's first call after a compaction event, a
    cut or a turn start (seed)."""
    from auto_research.models.types import ModelUsage, RoleModelConfig
    from auto_research.observability.costs import cost_for_call

    out: dict[str, Any] = {"summariser_calls": defaultdict(lambda: {"calls": 0, "usd": 0.0}),
                           "provider_compaction_calls": [], "after_events": defaultdict(
                               lambda: {"events": 0, "cache_write_tokens": 0, "usd": 0.0}),
                           "seat_totals": defaultdict(float)}
    for r in rows:
        if r.get("event") == "cost.call":
            d = r.get("data") or {}
            if d.get("role") in ("session_compactor", "compactor"):
                s = out["summariser_calls"][d["role"]]
                s["calls"] += 1
                s["usd"] += float(d.get("total_cost_usd") or 0)
    pending: dict[str, str] = {}
    for r in rows:
        actor, event = r.get("actor"), str(r.get("event") or "")
        data = r.get("data") or {}
        if actor not in SEAT_ROLE and not event.startswith("analyst.tool."):
            continue
        kind = None
        if event.endswith(".compaction") or event.endswith(".context_edit"):
            kind = event.rsplit(".", 1)[-1]
        elif event == "analyst.tool.compacted":
            kind, actor = "coding_span_cut", "analyst_lead"
        elif event.endswith(".turn_start"):
            kind = "turn start"
        if kind:
            pending[actor] = kind
            continue
        part = data.get("history") or {}
        if part.get("part") != "model":
            continue
        response = json.loads(part["response_json"])
        usage = ModelUsage(**{k: int((response.get("usage") or {}).get(k) or 0)
                              for k in ModelUsage.model_fields if k != "vendor"})
        model = data.get("model") or ""
        provider = "anthropic" if model.startswith("claude") else "openai"
        config = RoleModelConfig(name="x", provider=provider, model=model)
        cost = cost_for_call(SEAT_ROLE[actor], config, usage)
        out["seat_totals"][actor] += cost.total_cost_usd
        if any(isinstance(p, dict) and p.get("type") == "compaction"
               for p in response.get("provider_parts") or ()):
            out["provider_compaction_calls"].append({"seat": actor, "usd": round(cost.total_cost_usd, 4),
                                                     "usage": usage.model_dump()})
        if actor in pending:
            entry = out["after_events"][(actor, pending.pop(actor))]
            entry["events"] += 1
            entry["cache_write_tokens"] += usage.cache_write_tokens
            entry["usd"] += cost_for_call(SEAT_ROLE[actor], config, ModelUsage(
                cache_write_tokens=usage.cache_write_tokens)).total_cost_usd
    return {"summariser_calls": dict(out["summariser_calls"]),
            "provider_compaction_calls": out["provider_compaction_calls"],
            "after_events": {f"{a} after {k}": v for (a, k), v in out["after_events"].items()},
            "seat_totals": dict(out["seat_totals"])}


# ── the reports ────────────────────────────────────────────────────────────────────────────────


def _share(tokens: int, window: int | None) -> str:
    return f"{tokens:,} ({100 * tokens / window:.1f}%)" if window else f"{tokens:,}"


def write_sizes(sizes: list[dict]) -> None:
    lines = ["# Compaction replay — per-class sizes (phase A, code alone)", "",
             "Estimated tokens (characters / 3.5) per information class, before and after one "
             "compaction by code alone, with the share of the seat's window. C5 system prompt and "
             "tools; C4 task, human words, other members' texts; C3 planning (calls' arguments, "
             "channel and pipeline results, code facts); C2 reasoning (visible text, thinking "
             "parts); C1 tool results.", ""]
    head = "| point | seat | model | kind | reason | window | prompt the run measured | " + " | ".join(
        f"{c} before → after" for c in ("C5", "C4", "C3", "C2", "C1")) + " | total before → after |"
    lines += [head, "|" + "---|" * (head.count("|") - 1)]
    for s in sizes:
        b, a, w = s["before"], s["after"], s["window"]
        cells = [f"{_share(b[c], w)} → {_share(a[c], w)}" for c in ("c5", "c4", "c3", "c2", "c1")]
        lines.append(f"| {s['point']} | {s['seat']} | {s['model']} | {s['kind']} | {s['reason']} | "
                     f"{w:,} | {_share(s['measured_prompt'], w)} | " + " | ".join(cells) + f" | {_share(sum(b.values()), w)} → "
                     f"{_share(sum(a.values()), w)} |")
    lines += ["", "## Survival by code (phase A record)", "",
              "| point | human words | peer texts | texts to coder | gate/review | task | latest failure |",
              "|---|---|---|---|---|---|---|"]
    for s in sizes:
        v = s["survival"]
        lines.append(f"| {s['point']} | {v['human_words']} | {v['peer_texts']} | {v['texts_to_coder']} "
                     f"| {v['gate_and_review_results']} | {v['task_restated']} | {v['latest_failure_whole']} |")
    (OUT / "sizes.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_costs(bill, forks, skipped, paid_by_runs, sizes) -> None:
    lines = ["# Compaction replay — the bill", "", "## Every model call made by this experiment", "",
             "| # | point | model | input | cache read | cache write | output | USD |",
             "|---|---|---|---|---|---|---|---|"]
    total = 0.0
    sub_run: dict[str, float] = defaultdict(float)
    sub_seat: dict[str, float] = defaultdict(float)
    for i, b in enumerate(bill, 1):
        if "error" in b:
            lines.append(f"| {i} | {b['point']} | {b['model']} | error: {b['error'][:80]} | | | | 0 |")
            continue
        u = b.get("usage") or {}
        usd = b.get("usd") or 0.0
        total += usd
        run, seat = b["point"].split(".")[0], b["point"].split(".")[1]
        sub_run[run] += usd
        sub_seat[f"{run}.{seat}"] += usd
        tag = f" ({b['attempt']}, stopped)" if b.get("attempt") else ""
        lines.append(f"| {i} | {b['point']}{tag} | {b['model']} | {u.get('input_tokens', 0):,} | "
                     f"{u.get('cache_read_tokens', 0):,} | {u.get('cache_write_tokens', 0):,} | "
                     f"{u.get('output_tokens', 0):,} | {usd:.4f} |")
    lines += ["", f"**Total: ${total:.2f}**", "", "Subtotals per ledger:", ""]
    lines += [f"- {k}: ${v:.2f}" for k, v in sorted(sub_run.items())]
    lines += ["", "Subtotals per seat:", ""] + [f"- {k}: ${v:.2f}" for k, v in sorted(sub_seat.items())]
    if skipped:
        lines += ["", "Skipped (refused by the spend ledger: its reservation would pass the cap):", ""]
        lines += [f"- {s['point']}: {s.get('why', '')}" for s in skipped]
    lines += ["", "## Our forks: outcome", "",
              "| point | seat | kind | mode | est. $ | paid $ | fork input | after (tokens, % window) | survival |",
              "|---|---|---|---|---|---|---|---|---|"]
    for f in forks:
        v = f["survival"]
        lines.append(f"| {f['point']} | {f['seat']} | {f['kind']} | {f['mode']} | {f['estimated_usd']} | "
                     f"{f['paid_usd']} | {f['fork_input']} | {_share(sum(f['after'].values()), f['window'])} | "
                     f"human {v['human_words']}, peers {v['peer_texts']}, coder {v['texts_to_coder']}, "
                     f"gate {v['gate_and_review_results']}, failure {v['latest_failure_whole']} |")
    lines += ["", "## What the runs paid around their own compactions", ""]
    for run, paid in paid_by_runs.items():
        lines += [f"### {run}", ""]
        for role, s in paid["summariser_calls"].items():
            lines.append(f"- summariser role `{role}`: {s['calls']} call(s), ${s['usd']:.2f}")
        pc = paid["provider_compaction_calls"]
        if pc:
            lines.append(f"- calls carrying a provider compaction: {len(pc)}, "
                         f"${sum(c['usd'] for c in pc):.2f}")
        for k, v in sorted(paid["after_events"].items()):
            lines.append(f"- first call {k}: {v['events']} time(s), {v['cache_write_tokens']:,} "
                         f"cache-write tokens, ${v['usd']:.2f}")
        lines.append("- seat totals (all calls): " + ", ".join(
            f"{a} ${t:.2f}" for a, t in sorted(paid["seat_totals"].items())))
        lines.append("")
    lines += ["## Side by side, per seat", "",
              "Ours per compaction = the fork (paid, cold cache) + the next call writing the "
              "compacted context (its tokens after compaction × the seat's cache-write rate).", ""]
    from auto_research.models import resolve
    from auto_research.models.types import ModelUsage
    from auto_research.observability.costs import cost_for_call

    lines += ["| point | ours: fork $ | ours: next-call write $ | theirs at this seat: after-event writes $ (events) |",
              "|---|---|---|---|"]
    for f in forks:
        handle = next((h for h in resolve(SEAT_ROLE[f["seat"]]).handles
                       if h.config.model == f["model"]), None)
        write = (cost_for_call(SEAT_ROLE[f["seat"]], handle.config, ModelUsage(
            cache_write_tokens=sum(f["after"].values()))).total_cost_usd if handle else 0.0)
        theirs = paid_by_runs[next(r for r in RUNS if r.startswith(f["run"][:12]))]["after_events"]
        mine = {k: v for k, v in theirs.items() if k.startswith(f["seat"] + " after")}
        lines.append(f"| {f['point']} | {f['paid_usd']:.3f} | {write:.3f} | " + "; ".join(
            f"{k.split(' after ', 1)[1]} ${v['usd']:.2f} ({v['events']})" for k, v in sorted(mine.items())) + " |")
    (OUT / "costs.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", action="store_true",
                        help="write the billing test plan with dry-run estimates (no model call)")
    parser.add_argument("--preview", type=Path, default=None,
                        help="write preview records from recorded fork answers into this folder")
    parser.add_argument("--live", type=float, default=None, metavar="CAP",
                        help="run the billing test under this all-inclusive USD cap (the user's go)")
    args = parser.parse_args()
    if args.preview is not None:
        PREVIEW_DIR = args.preview
    mode = "live" if args.live is not None else "plan" if args.plan else (
        "preview" if args.preview is not None else "free")
    asyncio.run(main(mode, args.live))

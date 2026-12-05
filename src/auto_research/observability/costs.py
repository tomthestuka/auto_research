"""Per-call LLM cost accounting, accumulated per run and recorded in the monitor ledger.

Cost is priced at the rates the run's launch resolved from aggregated online sources (models.dev,
then litellm's live map, then ``config/models.yaml`` ``priceMTk``; ``observability.prices``, user
ruling 2026-11-30) and recorded on the ledger (``cost.prices``); a resume books at what its launch
recorded. The four neutral :class:`ModelUsage` token classes are non-overlapping, so cost is a plain
weighted sum.

**Where cost is written:** into the run's **monitor JSONL**, as one ``cost.call`` event per call
plus a cumulative ``cost_usd_total`` stamped on *every* monitor event. The monitor JSONL is the
single source of truth for a run ([J1]) — recording and replay both read it, so a parallel cost log
can neither drift from it nor need per-run attribution bolted on. (The pre-2026-07-29
``<runtime_dir>/cost_ledger.jsonl`` is gone: it was a second, run-blind log whose rows also
under-counted, and nothing derived from it that the event stream cannot answer.)

A :class:`CostMeter` is installed per run by ``run_research`` and found through a
:class:`~contextvars.ContextVar`, because the cost chokepoint
(:func:`~auto_research.observability.tracing.traced_model_call`) sits far below any run object.
Calls made with no meter installed — a bare probe script, an isolated live test — are simply not
accumulated; wire a meter (``install_cost_meter(monitor=…)``) when such a caller wants the record.
"""

import os
from contextvars import ContextVar
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from auto_research.env import runtime_data_dir  # noqa: F401 — re-exported for observability callers
from auto_research.models.types import ModelUsage, ProviderName, RoleModelConfig
from auto_research.observability.prices import (
    PRICES_EVENT,
    ModelPrice,
    PriceBook,
    litellm_candidates,
    unbound_price,
)


class TokenRates(BaseModel):
    """Per-token USD rates for one model's four billable token classes."""

    model_config = ConfigDict(extra="forbid")

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(ge=0)
    cache_write: float = Field(ge=0)
    source: str  # which source priced this call: "models.dev", "litellm", "config", or "a+b" (highest)


class CallCost(BaseModel):
    """One priced LLM call — the payload of a ``cost.call`` monitor event.

    Token classes mirror :class:`ModelUsage` (non-overlapping). Cost is broken out per class so a
    rollup can attribute spend to caching vs. fresh input vs. output. Every field defaults, so a
    row recorded by an older/newer build still validates.
    """

    model_config = ConfigDict(extra="forbid")

    role: str
    member: str
    provider: ProviderName | str
    model: str
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)
    input_cost_usd: float = Field(default=0.0, ge=0)
    output_cost_usd: float = Field(default=0.0, ge=0)
    cache_read_cost_usd: float = Field(default=0.0, ge=0)
    cache_write_cost_usd: float = Field(default=0.0, ge=0)
    total_cost_usd: float = Field(default=0.0, ge=0)
    failed_attempt: bool = False
    """The call raised after the vendor had billed tokens (a stream cut by silence or the backstop,
    an error event, an answer our extraction refused): booked from the usage it reported."""
    price_source: str = "config"
    billed: str = "api"
    """Who pays (row AUTH): ``api`` (a metered key) or ``subscription`` (an official agent harness on
    its vendor's login, ``models.logins``); its dollar figure is the runtime's own report either way."""
    """Which source priced this row: ``models.dev`` | ``litellm`` | ``config`` | ``<a>+<b>`` (the
    highest of both, a provider priced by time of day) | ``claude_sdk`` (the coder's Agent-SDK
    session reports its own dollar cost, so no token pricing of ours is involved)."""


# Cached once: importing litellm is heavy. Read only for context windows; prices come from
# ``observability.prices``.
_LITELLM_MODEL_COST: dict | None = None
_LITELLM_TRIED = False


def _litellm_model_cost() -> dict:
    """Return litellm's ``model_cost`` map (lazy, cached). ``{}`` if litellm is unavailable."""

    global _LITELLM_MODEL_COST, _LITELLM_TRIED
    if not _LITELLM_TRIED:
        _LITELLM_TRIED = True
        try:
            # litellm's import loads a `.env` from wherever it finds one unless its mode is
            # PRODUCTION (`litellm._process_defaults.apply_process_defaults`); our keys are loaded
            # by `env.py` alone (user ruling 2026-12-02).
            os.environ["LITELLM_MODE"] = "PRODUCTION"
            import litellm  # heavy import — done once, only for the context windows

            _LITELLM_MODEL_COST = dict(litellm.model_cost)
        except Exception:  # noqa: BLE001 — any litellm import/attr failure → no window known
            _LITELLM_MODEL_COST = {}
    return _LITELLM_MODEL_COST or {}


_litellm_candidates = litellm_candidates


def context_window_for(config: RoleModelConfig) -> int | None:
    """The member's input limit in tokens: ``config.context_tokens`` when set (an override, e.g. a
    vendor that truncates silently before its window), else litellm's ``max_input_tokens`` (board
    B5, 2026-10-18). ``None`` when neither knows."""

    if config.context_tokens:
        return int(config.context_tokens)
    cost = _litellm_model_cost()
    for key in _litellm_candidates(config.provider, config.model):
        entry = cost.get(key) or {}
        window = entry.get("max_input_tokens")
        if isinstance(window, int | float) and window > 0:
            return int(window)
    return None


def _token_rates(price: ModelPrice) -> TokenRates:
    """A price (USD per million tokens) as per-token rates."""

    return TokenRates(
        input=price.input / 1_000_000,
        output=price.output / 1_000_000,
        cache_read=price.cache_read / 1_000_000,
        cache_write=price.cache_write / 1_000_000,
        source=price.source,
    )


def token_rates_for(config: RoleModelConfig) -> TokenRates:
    """The rates a call of ``config`` is booked at: in a run, the rates its launch resolved and
    recorded (``cost.prices``, bound to the run's meter); outside one, or for a model the run's book
    does not hold, the cached source copies (never a fetch), then ``priceMTk``."""

    meter = current_cost_meter()
    book = meter.prices if meter is not None else None
    price = book.lookup(config.provider, config.model) if book is not None else None
    return _token_rates(price if price is not None else unbound_price(config))


def cost_for_call(role: str, config: RoleModelConfig, usage: ModelUsage) -> CallCost:
    """Price one call from resolved rates and token usage.

    Prices each non-overlapping token class at its own rate; ``reasoning_tokens`` carries no separate
    charge (it is a subset of ``output_tokens``, already priced).
    """

    rates = token_rates_for(config)
    input_cost = usage.input_tokens * rates.input
    output_cost = usage.output_tokens * rates.output
    cache_read_cost = usage.cache_read_tokens * rates.cache_read
    cache_write_cost = usage.cache_write_tokens * rates.cache_write
    return CallCost(
        role=role,
        member=config.name,
        provider=config.provider,
        model=config.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        input_cost_usd=input_cost,
        output_cost_usd=output_cost,
        cache_read_cost_usd=cache_read_cost,
        cache_write_cost_usd=cache_write_cost,
        total_cost_usd=input_cost + output_cost + cache_read_cost + cache_write_cost,
        price_source=rates.source,
    )


class CostMeter:
    """Run-scoped accumulator of LLM spend, recording each call into the monitor ledger.

    Two producers feed it, and both land in the same ``cost.call`` event stream:

    - our own provider calls, priced here from token usage (``record_call``);
    - the tool-authoring **coder**, which is the Claude Agent SDK — a separate process making its
      own API calls, so it never passes through our provider layer. Its ``ResultMessage``
      reports a *session-cumulative* dollar figure, which ``record_session_total`` converts to a
      per-turn delta (``price_source="claude_sdk"``, no token attribution of ours).

    Recording is best-effort: a monitor fault degrades to "no event" rather than breaking a real
    model call (the [J2] rationale), and the running total is kept regardless.
    """

    def __init__(self, *, run_id: str = "", monitor: Any | None = None) -> None:
        self.run_id = run_id
        self.monitor = monitor  # duck-typed RunMonitor (kept loose to avoid an import cycle)
        self._lock = Lock()
        self._total_usd = 0.0
        self._calls = 0
        self._session_totals: dict[str, float] = {}
        #: The run's resolved prices (``observability.prices``), bound at launch or from the ledger on
        #: a resume; ``None`` until then (every call then priced from the cached copies and config).
        self.prices: PriceBook | None = None

    async def bind_prices(self, book: PriceBook) -> None:
        """Book every later call at ``book`` and record it on the ledger (``cost.prices``), once per
        run: a resume binds the recorded book through :meth:`seed_from_ledger` instead."""

        self.prices = book
        if self.monitor is not None:
            await self.monitor.record("run", PRICES_EVENT, level=3, summary=book.summary(),
                                      data=book.model_dump(mode="json"))

    @property
    def total_usd(self) -> float:
        """Accumulated USD spend so far in this run."""

        with self._lock:
            return self._total_usd

    @property
    def calls(self) -> int:
        """Number of priced calls accumulated so far."""

        with self._lock:
            return self._calls

    def snapshot(self) -> dict[str, float | int]:
        """Return ``{"total_usd", "calls"}`` as one consistent reading."""

        with self._lock:
            return {"total_usd": self._total_usd, "calls": self._calls}

    def seed_from_ledger(self, path: str | Path) -> float:
        """Start from the spend already recorded in ``path``; return the seeded total.

        A resumed run builds a fresh meter in a new process, so without this the accumulated
        figure stamped on every line restarts at $0.00 mid-run and reads as though the run had
        spent nothing (observed 2026-07-29: $8.80 before a kill, then a running total counting up
        from zero). The ledger is the record, so the meter reads its own history back. A fresh
        run's ledger holds no ``cost.call`` rows, which makes this a no-op there.

        A started run's ledger (one holding ``run.start``) also gives back the prices its launch
        recorded (the last ``cost.prices`` line), bound so the resume books at them and never fetches;
        a launch that never started (no ``run.start``) starts afresh and resolves its own.
        """

        from auto_research.monitor.events import read_rows

        total, calls = 0.0, 0
        started, recorded = False, None
        for event in read_rows(path, needles=('"cost.call"', f'"{PRICES_EVENT}"', '"run.start"')):
            name = event.get("event")
            if name == "run.start":
                started = True
            elif name == PRICES_EVENT:
                recorded = event.get("data") or {}
            elif name == "cost.call":
                total += float((event.get("data") or {}).get("total_cost_usd", 0.0) or 0.0)
                calls += 1
        if started and recorded is not None:
            self.prices = PriceBook.model_validate(recorded)
        if calls:
            with self._lock:
                self._total_usd += total
                self._calls += calls
        return total

    async def record_call(
        self, role: str, config: RoleModelConfig, usage: ModelUsage, *, failed_attempt: bool = False,
        billed: str = "api",
    ) -> CallCost:
        """Price one provider call, add it to the running total, and log a ``cost.call`` event;
        ``failed_attempt`` marks a call that raised after billing (``CallCost.failed_attempt``),
        ``billed`` who pays for it (``CallCost.billed``)."""

        cost = cost_for_call(role, config, usage)
        if failed_attempt:
            cost = cost.model_copy(update={"failed_attempt": True})
        if billed != "api":
            cost = cost.model_copy(update={"billed": billed})
        await self._add(cost)
        return cost

    async def record_session_total(
        self,
        *,
        role: str,
        member: str,
        provider: str,
        model: str,
        session_id: str,
        cumulative_usd: float,
        billed: str = "api",
    ) -> float:
        """Record an externally-priced session's **delta** and return it.

        ``cumulative_usd`` is the session total reported so far (the Claude Agent SDK's
        ``ResultMessage.total_cost_usd``, which grows across a session's turns), so only the
        increment since the last reading is new spend.
        """

        with self._lock:
            previous = self._session_totals.get(session_id, 0.0)
            delta = max(0.0, float(cumulative_usd) - previous)
            self._session_totals[session_id] = max(previous, float(cumulative_usd))
        cost = CallCost(
            role=role,
            member=member,
            provider=provider,
            model=model,
            total_cost_usd=delta,
            price_source="claude_sdk",
            billed=billed,
        )
        await self._add(cost)
        return delta

    async def _add(self, cost: CallCost) -> None:
        """Accumulate one priced call, then emit its ``cost.call`` monitor event.

        The total is updated **before** the event is recorded (and the lock released before that
        call) so the event's own stamped ``cost_usd_total`` already includes this call, and the
        monitor can read the meter without contending for its lock.
        """

        with self._lock:
            self._total_usd += cost.total_cost_usd
            self._calls += 1
        monitor = self.monitor
        if monitor is None:
            return
        from auto_research.monitor.events import CURRENT_INSTANCE

        # The unit instance whose turn made the call (a coder's or co-lead's: its holder's), when one
        # runs in this context; ``monitor.metrics`` sums cost and tokens per instance and subtree.
        instance = CURRENT_INSTANCE.get()
        try:
            await monitor.record(
                "run",
                "cost.call",
                level=10,
                summary=(
                    f"{cost.role}/{cost.member} ${cost.total_cost_usd:.4f} "
                    f"({cost.price_source})" + (" failed attempt" if cost.failed_attempt else "")
                ),
                data={**cost.model_dump(mode="json"), **({"instance": instance} if instance else {})},
            )
        except Exception:  # noqa: BLE001 — cost accounting never breaks a real model call
            pass


_CURRENT_METER: ContextVar[CostMeter | None] = ContextVar("auto_research_cost_meter", default=None)


def install_cost_meter(*, run_id: str = "", monitor: Any | None = None) -> CostMeter:
    """Create a :class:`CostMeter` for this run and make it the current one.

    Set from ``run_research`` before any model client exists: the meter object is shared by every
    task spawned afterwards (a task inherits a copy of the context, and the copy holds the same
    meter), so all of a run's spend accumulates in one place. When the monitor already has a
    ledger, the meter seeds itself from it, so a **resumed** run keeps counting from what the run
    had already spent instead of restarting at zero.
    """

    meter = CostMeter(run_id=run_id, monitor=monitor)
    ledger = getattr(monitor, "jsonl_path", None) if monitor is not None else None
    if ledger is not None:
        meter.seed_from_ledger(ledger)
    _CURRENT_METER.set(meter)
    return meter


def current_cost_meter() -> CostMeter | None:
    """Return the meter installed for the current run, or ``None`` outside a metered run."""

    return _CURRENT_METER.get()

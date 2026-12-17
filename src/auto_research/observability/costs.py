"""Per-call LLM cost accounting, accumulated per run and recorded in the monitor ledger.

Dollars come from outside (user rulings 2026-12-02): every call of our own harness, every Codex
unit request and every coder (Codex) request is priced by litellm's cost functions over the
vendor's own usage object (:attr:`ModelUsage.vendor`), at the price map the run's launch took and
recorded (``observability.prices``); a claude-agent-sdk unit's spend is Claude Code's own
``total_cost_usd`` (:meth:`CostMeter.record_session_total`). We keep no price arithmetic of ours.

**Where cost is written:** into the run's **monitor JSONL**, as one ``cost.call`` event per call
plus a cumulative ``cost_usd_total`` stamped on *every* monitor event. The monitor JSONL is the
single source of truth for a run ([J1]): recording and replay both read it.

A :class:`CostMeter` is installed per run by ``run_research`` and found through a
:class:`~contextvars.ContextVar`, because the cost chokepoint
(:func:`~auto_research.observability.tracing.traced_model_call`) sits far below any run object.
Calls made with no meter installed (a bare probe script, an isolated live test) are not
accumulated; wire a meter (``install_cost_meter(monitor=…)``) when such a caller wants the record.
"""

from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from auto_research.env import runtime_data_dir  # noqa: F401 — re-exported for observability callers
from auto_research.models.types import ModelUsage, ProviderName, RoleModelConfig
from auto_research.observability import prices
from auto_research.observability.prices import PriceMap

#: ``CallCost.price_source`` values.
LITELLM, LITELLM_COUNTS, CLAUDE_SDK, UNPRICED = "litellm", "litellm_counts", "claude_sdk", "unpriced"


class CallCost(BaseModel):
    """One priced LLM call: the payload of a ``cost.call`` monitor event.

    Token classes mirror :class:`ModelUsage` (non-overlapping), for display. The dollars are
    litellm's: its prompt side (fresh input, cache reads and writes at their own rates) and its
    completion side. Every field but the four names defaults; a row recorded before 2026-12-02
    (with ``cache_read_cost_usd``) is read as JSON by the ledger's readers, never validated.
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
    """litellm's prompt-side cost: fresh input, cache reads and cache writes."""
    output_cost_usd: float = Field(default=0.0, ge=0)
    total_cost_usd: float = Field(default=0.0, ge=0)
    failed_attempt: bool = False
    """The call raised after the vendor had billed tokens (a stream cut by silence or the backstop,
    an error event, an answer our extraction refused): booked from the usage it reported."""
    price_source: str = LITELLM
    """``litellm`` (the vendor's usage object) | ``litellm_counts`` (a usage known only by its
    counts, reshaped into the vendor's object) | ``claude_sdk`` (Claude Code's own cost of a
    session) | ``unpriced`` (litellm refused it: ``price_error`` says why; booked at $0)."""
    price_error: str | None = None
    usage: dict[str, Any] | None = None
    """The vendor's usage object the row was priced from (``ModelUsage.vendor``)."""
    billed: str = "api"
    """Who pays (row AUTH): ``api`` (a metered key) or ``subscription`` (an official agent harness on
    its vendor's login, ``models.logins``); the dollar figure is priced as any call's (Claude Code's
    own report for a claude-agent-sdk process, litellm's for a Codex response), the list price of what
    a subscription covers (``run.metrics`` ``subscription_usd``)."""


def context_window_for(config: RoleModelConfig) -> int | None:
    """The member's input limit in tokens: ``config.context_tokens`` when set (an override, e.g. a
    vendor that truncates silently before its window), else litellm's ``max_input_tokens`` (board
    B5, 2026-10-18). ``None`` when neither knows."""

    if config.context_tokens:
        return int(config.context_tokens)
    try:
        held = prices.litellm().model_cost
        keys = prices.map_keys(config.provider, config.model)
    except Exception:  # noqa: BLE001 — litellm unavailable: no window known
        return None
    for key in keys:
        window = (held.get(key) or {}).get("max_input_tokens")
        if isinstance(window, int | float) and window > 0:
            return int(window)
    return None


def vendor_usage(provider: str, usage: ModelUsage) -> dict[str, Any]:
    """The vendor's usage object of ``usage``: its own when the adapter kept it, else its counts in
    the vendor's shape (Anthropic's ``usage``; Gemini's ``usageMetadata``; an OpenAI-dialect
    Responses ``usage`` for the other four): a usage known only by its counts (a test double)."""

    if usage.vendor is not None:
        return usage.vendor
    if provider == "anthropic":
        return {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
                "cache_read_input_tokens": usage.cache_read_tokens,
                "cache_creation_input_tokens": usage.cache_write_tokens}
    if provider == "google":
        return {"promptTokenCount": usage.input_tokens + usage.cache_read_tokens,
                "cachedContentTokenCount": usage.cache_read_tokens,
                "candidatesTokenCount": usage.output_tokens - usage.reasoning_tokens,
                "thoughtsTokenCount": usage.reasoning_tokens,
                "totalTokenCount": usage.input_tokens + usage.cache_read_tokens + usage.output_tokens}
    total = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
    return {"input_tokens": total,
            "input_tokens_details": {"cached_tokens": usage.cache_read_tokens,
                                     "cache_write_tokens": usage.cache_write_tokens},
            "output_tokens": usage.output_tokens,
            "output_tokens_details": {"reasoning_tokens": usage.reasoning_tokens},
            "total_tokens": total + usage.output_tokens}


def _litellm_usage(provider: str, raw: dict[str, Any]) -> Any:
    """litellm's ``Usage`` for a vendor's usage object (litellm internals, pinned by version and by
    ``tests/test_litellm_pricing.py``)."""

    if provider == "anthropic":
        from litellm.llms.anthropic.chat.transformation import AnthropicConfig

        return AnthropicConfig().calculate_usage(raw, reasoning_content=None)
    if provider == "google":
        from litellm.llms.vertex_ai.gemini.vertex_and_google_ai_studio_gemini import VertexGeminiConfig

        return VertexGeminiConfig._calculate_usage({"usageMetadata": raw})
    from litellm.responses.utils import ResponseAPILoggingUtils

    return ResponseAPILoggingUtils.transform_response_api_usage_to_chat_usage(raw)


def cost_for_call(role: str, config: RoleModelConfig, usage: ModelUsage,
                  prices_map: PriceMap | None = None) -> CallCost:
    """Price one call: litellm's ``cost_per_token`` over the vendor's usage object, at the model's
    entry in ``prices_map`` (the run's, recorded on ``run.start``), handed to litellm as the
    model's information; with no map, or a model it does not record, at litellm's own map. A call
    litellm refuses is booked ``unpriced`` at $0 with its reason, never raised: cost accounting
    never breaks a model call (preflight refuses a member litellm cannot price, so a run meets this
    only for a member outside its config)."""

    raw = vendor_usage(config.provider, usage)
    row = CallCost(
        role=role, member=config.name, provider=config.provider, model=config.model,
        input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens, cache_write_tokens=usage.cache_write_tokens,
        reasoning_tokens=usage.reasoning_tokens, usage=raw,
        price_source=LITELLM if usage.vendor is not None else LITELLM_COUNTS)
    found = prices_map.entry_for(config.provider, config.model) if prices_map is not None else None
    try:
        prompt, completion = prices.litellm().cost_per_token(
            model=config.model, custom_llm_provider=prices.provider_of(config.provider),
            usage_object=_litellm_usage(config.provider, raw),
            requested_model_info_override={**found[1], "key": found[0]} if found is not None else None)
    except Exception as exc:  # noqa: BLE001 — recorded on the row, never raised into the call
        return row.model_copy(update={"price_source": UNPRICED,
                                      "price_error": f"{type(exc).__name__}: {str(exc)[:300]}"})
    return row.model_copy(update={"input_cost_usd": float(prompt), "output_cost_usd": float(completion),
                                  "total_cost_usd": float(prompt) + float(completion)})


class CostMeter:
    """Run-scoped accumulator of LLM spend, recording each call into the monitor ledger.

    Two producers feed it, and both land in the same ``cost.call`` event stream:

    - calls litellm prices from the vendor's usage object (``record_call``, :meth:`record`): our
      own provider calls, Codex unit requests, the Codex coder's requests;
    - a Claude Code process (a claude-agent-sdk unit, the Claude coder), whose ``ResultMessage``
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
        #: The litellm price map the run is priced at (``observability.prices``): taken at launch
        #: (preflight ``model_prices``) and recorded on ``run.start``, or read back from it on a
        #: resume; ``None`` until then.
        self.prices: PriceMap | None = None
        #: A resumed run whose ``run.start`` recorded no price map (launched before 2026-12-02):
        #: the preflight item then binds the map loaded now and warns.
        self.unrecorded_prices = False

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

        A started run's ledger (one holding ``run.start``) also gives back the price map its launch
        recorded there (``prices``), so the resume prices as its launch did; a launch that never
        started (no ``run.start``) takes its own.
        """

        from auto_research.monitor.events import read_rows

        total, calls = 0.0, 0
        start: dict[str, Any] | None = None
        for event in read_rows(path, needles=('"cost.call"', '"run.start"')):
            name = event.get("event")
            if name == "run.start" and start is None:
                start = event.get("data") or {}
            elif name == "cost.call":
                total += float((event.get("data") or {}).get("total_cost_usd", 0.0) or 0.0)
                calls += 1
        if start is not None:
            recorded = start.get("prices")
            self.prices = PriceMap.model_validate(recorded) if recorded is not None else None
            self.unrecorded_prices = recorded is None
        if calls:
            with self._lock:
                self._total_usd += total
                self._calls += calls
        return total

    async def record_call(
        self, role: str, config: RoleModelConfig, usage: ModelUsage, *, failed_attempt: bool = False,
        billed: str = "api", link: Mapping[str, Any] | None = None,
    ) -> CallCost:
        """Price one provider call, add it to the running total, and log a ``cost.call`` event;
        ``failed_attempt`` marks a call that raised after billing (``CallCost.failed_attempt``),
        ``billed`` who pays for it (``CallCost.billed``), ``link`` the coding link it served
        (:meth:`record`)."""

        cost = cost_for_call(role, config, usage, self.prices)
        if failed_attempt:
            cost = cost.model_copy(update={"failed_attempt": True})
        if billed != "api":
            cost = cost.model_copy(update={"billed": billed})
        await self.record(cost, link=link)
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
        link: Mapping[str, Any] | None = None,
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
            price_source=CLAUDE_SDK,
            billed=billed,
        )
        await self.record(cost, link=link)
        return delta

    async def record(self, cost: CallCost, *, link: Mapping[str, Any] | None = None) -> None:
        """Accumulate one priced call, then emit its ``cost.call`` monitor event; ``link`` (a coder's
        call: ``group`` and ``link`` of the coding link it served, as its ``coder.session_start`` names
        them) joins the event's data when given.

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
                data={**cost.model_dump(mode="json"), **({"instance": instance} if instance else {}),
                      **dict(link or {})},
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

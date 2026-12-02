"""LangSmith tracing wrapper for provider calls.

Every model call of our own harness funnels through here, so this is where its cost is priced
(``observability.costs.cost_for_call``: litellm over the vendor's usage object) and recorded into the
run's :class:`~auto_research.observability.costs.CostMeter`, which writes one ``cost.call`` event
into the monitor JSONL (the run's single source of truth); when tracing is on, the same dollars go
onto the LangSmith run through its documented path, ``run.set(usage_metadata=…)`` with the token
counts and ``input_cost``/``output_cost``/``total_cost``
(docs.langchain.com/langsmith/log-llm-trace, "Provide token and cost information").
"""

from collections.abc import Awaitable, Callable
import os

from auto_research.models.types import ModelResponse, RoleModelConfig
from auto_research.observability.costs import CallCost, cost_for_call, current_cost_meter


def usage_metadata(cost: CallCost) -> dict:
    """LangSmith's ``usage_metadata`` for a priced call: ``input_tokens`` is the whole prompt, the
    cached and written subsets in ``input_token_details``, and the call's dollars as priced."""
    total_input = cost.input_tokens + cost.cache_read_tokens + cost.cache_write_tokens
    return {
        "input_tokens": total_input,
        "output_tokens": cost.output_tokens,
        "total_tokens": total_input + cost.output_tokens,
        "input_token_details": {"cache_read": cost.cache_read_tokens, "cache_creation": cost.cache_write_tokens},
        "output_token_details": {"reasoning": cost.reasoning_tokens},
        "input_cost": cost.input_cost_usd,
        "output_cost": cost.output_cost_usd,
        "total_cost": cost.total_cost_usd,
    }


def _annotate_langsmith(cost: CallCost) -> None:
    """Set the call's usage and dollars on the current LangSmith run (best-effort, never fatal)."""
    try:
        from langsmith import get_current_run_tree

        run = get_current_run_tree()
        if run is not None:
            run.set(usage_metadata=usage_metadata(cost))
    except Exception:  # noqa: BLE001 — observability must never break a real model call
        pass


async def traced_model_call(
    *,
    role: str,
    config: RoleModelConfig,
    provider_call: Callable[[], Awaitable[ModelResponse]],
) -> ModelResponse:
    """Run a provider call under LangSmith tracing, price it once and record it on the run's meter.

    With no meter installed (a bare probe, an isolated unit/live test), the call runs unchanged and
    is not accumulated: there is no cost log outside a run's monitor ledger.
    """

    priced: list[CallCost] = []

    async def _priced() -> ModelResponse:
        response = await provider_call()
        cost = cost_for_call(role, config, response.usage)
        priced.append(cost)
        _annotate_langsmith(cost)  # inside the traced span, so it reaches its run
        return response

    if os.getenv("LANGCHAIN_TRACING_V2", "").lower() == "true":
        from langsmith import traceable

        runner = traceable(
            name="llm_call",
            run_type="llm",
            metadata={
                "role": role,
                "member": config.name,
                "provider": config.provider,
                "model": config.model,
                "ls_provider": config.provider,
                "ls_model_name": config.model,
            },
        )(_priced)
    else:
        runner = _priced

    try:
        response = await runner()
    except BaseException as exc:
        # An adapter that raises AFTER a billable response still costs money (N6). The vendor
        # generated those tokens; only our own extraction rejected the turn. Usage rides on the
        # exception as `billed_usage` (see `_responses._raise_billed`), because the exception
        # *type* is the role layer's retry contract and must not change. Measured live
        # 2026-09-08: slot 5's two failing structured attempts (~195k input tokens) appear
        # neither in its ledger nor in its reported $29.23.
        #
        # A genuine provider refusal (a 4xx before generation) carries no `billed_usage` and is
        # correctly recorded as nothing — a request refused before any tokens is never billed.
        usage = getattr(exc, "billed_usage", None)
        if usage is not None:
            meter = current_cost_meter()
            if meter is not None:
                await meter.record_call(role, config, usage, failed_attempt=True)
        raise

    meter = current_cost_meter()
    if meter is not None and priced:
        await meter.record(priced[0])
    return response

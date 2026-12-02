"""Pricing is litellm's (user rulings 2026-12-02): every call of our harness, Codex's and the coder's
requests are priced by litellm's cost functions over the vendor's own usage object, at the map the
run's launch took and recorded on ``run.start``. The vendor usage objects below are recorded ones
(``logs/dev/c2-probe-20261202/``, ``u1`` probes); each total is computed by hand from the vendor's own
price page, so a litellm upgrade that moves a transformer, a rate or a tier fails here. Tests price
at the map bundled with the pinned litellm (``tests/conftest.py``)."""

from __future__ import annotations

import asyncio
import datetime
import json
from importlib import metadata

import pytest
import yaml

from auto_research.models.providers._responses import (
    _responses_usage,
    codex_breakdown_usage,
    codex_response_usage,
)
from auto_research.models.providers.anthropic import _anthropic_usage
from auto_research.models.types import ModelResponse, ModelUsage, RoleModelConfig
from auto_research.monitor import RunMonitor
from auto_research.observability import install_cost_meter, prices
from auto_research.observability.costs import cost_for_call
from auto_research.preflight import PreflightWarning, build_default_preflight

TERRA = RoleModelConfig(name="terra", provider="openai", model="gpt-5.6-terra")
SONNET = RoleModelConfig(name="sonnet", provider="anthropic", model="claude-sonnet-5")
FLASH = RoleModelConfig(name="flash", provider="deepseek", model="deepseek-flash")

# OpenAI's page (developers.openai.com/api/docs/pricing; .../guides/prompt-caching), gpt-5.6-terra,
# USD per token: input 2/M, cached input 0.20/M, output 12/M; a cache write 1.25x input for its 30-minute
# lifetime, 2.5x for 12 hours; every rate doubles above 272k input tokens.
T_IN, T_READ, T_OUT, T_W30, T_W12 = 2e-6, 0.2e-6, 12e-6, 2.5e-6, 5e-6
# Anthropic's page (platform.claude.com/docs/en/about-claude/pricing), claude-sonnet-5: input 2/M,
# output 10/M, cache read 0.1x, a 5-minute write 1.25x, a 1-hour write 2x.
S_IN, S_OUT, S_READ, S_W5, S_W1H = 2e-6, 10e-6, 0.2e-6, 2.5e-6, 4e-6

#: gpt-5.6-terra's two Responses usages (the probe's raw SSE, ``response.completed``).
OPENAI_TURN1 = {"input_tokens": 5476, "input_tokens_details": {
    "cached_tokens": 0, "cache_write_tokens": 5244,
    "cache_write_tokens_details": {"ttl_30m_tokens": 5244, "ttl_12h_tokens": 0}},
    "output_tokens": 137, "output_tokens_details": {"reasoning_tokens": 90}, "total_tokens": 5613}
OPENAI_TURN2 = {"input_tokens": 5584, "input_tokens_details": {
    "cache_write_tokens": 337, "cache_write_tokens_details": {"ttl_12h_tokens": 0, "ttl_30m_tokens": 337},
    "cached_tokens": 5244}, "output_tokens": 163, "output_tokens_details": {"reasoning_tokens": 85},
    "total_tokens": 5747}
#: claude-sonnet-5's final usages, without and with tool search (two passes billed in one usage).
ANTHROPIC_PLAIN = {"cache_creation": {"ephemeral_1h_input_tokens": 0, "ephemeral_5m_input_tokens": 7131},
                   "cache_creation_input_tokens": 7131, "cache_read_input_tokens": 0, "inference_geo": "global",
                   "input_tokens": 2, "output_tokens": 32, "output_tokens_details": {"thinking_tokens": 0},
                   "service_tier": "standard", "speed": "standard"}
ANTHROPIC_SEARCH = {"cache_creation": {"ephemeral_1h_input_tokens": 0, "ephemeral_5m_input_tokens": 1520},
                    "cache_creation_input_tokens": 1944, "cache_read_input_tokens": 12804, "inference_geo": "global",
                    "input_tokens": 4, "output_tokens": 203, "output_tokens_details": {"thinking_tokens": 14},
                    "server_tool_use": {"web_fetch_requests": 0, "web_search_requests": 0},
                    "service_tier": "standard", "speed": "standard"}
#: One Codex response's ``rawResponse/completed`` parameters (probe, gpt-5.6-luna).
CODEX_DONE = {"threadId": "t", "turnId": "u", "responseId": "r",
              "usage": {"totalTokens": 10534, "inputTokens": 10418, "cachedInputTokens": 0,
                        "cacheWriteInputTokens": 10415, "outputTokens": 116, "reasoningOutputTokens": 20},
              "usageMetadata": {"amount": None, "metadata": {
                  "input_tokens": 10418, "input_tokens_details": {
                      "cached_tokens": 0, "cache_write_tokens": 10415,
                      "cache_write_tokens_details": {"ttl_30m_tokens": 10415, "ttl_12h_tokens": 0}},
                  "output_tokens": 116, "output_tokens_details": {"reasoning_tokens": 20}, "total_tokens": 10534}}}


def _usd(config: RoleModelConfig, usage: ModelUsage) -> float:
    cost = cost_for_call("r", config, usage)
    assert cost.price_error is None, cost.price_error
    return cost.total_cost_usd


def test_gpt_5_6_responses_are_priced_with_their_cache_writes():
    """Writes are a subset of ``input_tokens``, priced at the write rate, never twice."""
    one = _responses_usage(OPENAI_TURN1)
    assert (one.input_tokens, one.cache_read_tokens, one.cache_write_tokens) == (232, 0, 5244)
    assert _usd(TERRA, one) == pytest.approx(232 * T_IN + 5244 * T_W30 + 137 * T_OUT)  # 0.015218
    two = _responses_usage(OPENAI_TURN2)
    assert _usd(TERRA, two) == pytest.approx(3 * T_IN + 5244 * T_READ + 337 * T_W30 + 163 * T_OUT)
    assert ModelResponse(usage=one).prompt_size() == 5476  # the size counts the prompt once


def test_gpt_5_6_twelve_hour_writes_and_the_272k_tier():
    twelve = _responses_usage({"input_tokens": 100_000, "input_tokens_details": {
        "cached_tokens": 0, "cache_write_tokens": 100_000,
        "cache_write_tokens_details": {"ttl_30m_tokens": 0, "ttl_12h_tokens": 100_000}}, "output_tokens": 0})
    assert _usd(TERRA, twelve) == pytest.approx(100_000 * T_W12)
    assert _usd(TERRA, _responses_usage({"input_tokens": 200_000, "output_tokens": 0})) == pytest.approx(200_000 * T_IN)
    # Above 272k input tokens the whole request is billed at the doubled rate.
    assert _usd(TERRA, _responses_usage({"input_tokens": 300_000, "output_tokens": 0})) == pytest.approx(
        300_000 * 2 * T_IN)


def test_anthropic_usages_price_five_minute_and_one_hour_writes():
    assert _usd(SONNET, _anthropic_usage(ANTHROPIC_PLAIN)) == pytest.approx(2 * S_IN + 7131 * S_W5 + 32 * S_OUT)
    # Both tool-search passes are billed: the final usage's totals (the 424 writes its 5-minute split
    # leaves uncovered are 5-minute writes too: the run writes no other).
    assert _usd(SONNET, _anthropic_usage(ANTHROPIC_SEARCH)) == pytest.approx(
        4 * S_IN + 12804 * S_READ + 1944 * S_W5 + 203 * S_OUT)
    hour = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 1_000_000,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 1_000_000}}
    assert _usd(SONNET, _anthropic_usage(hour)) == pytest.approx(1_000_000 * S_W1H)


@pytest.mark.parametrize(("hour", "rate"), [(2, 0.30), (8, 0.30), (20, 0.15)])
def test_deepseek_is_priced_at_the_hour_it_is_billed(hour, rate):
    """DeepSeek's page (api-docs.deepseek.com/quick_start/pricing): deepseek-flash input 0.30/M at
    peak, "Peak hours are 01:00 - 04:00 and 06:00 - 10:00 UTC, Monday through Friday", "Off-peak rates
    are half of the peak rates". The billing time is pinned through litellm's own context variable
    (undocumented: ``litellm._internal_context._billing_time``); 2026-12-02 is a Wednesday."""
    from litellm._internal_context import _billing_time

    token = _billing_time.set(datetime.datetime(2026, 12, 2, hour, 0, tzinfo=datetime.UTC))
    try:
        assert _usd(FLASH, _responses_usage({"input_tokens": 1_000_000, "output_tokens": 0})) == pytest.approx(rate)
    finally:
        _billing_time.reset(token)


def test_a_codex_response_is_priced_from_openais_own_usage_object():
    """``rawResponse/completed`` carries OpenAI's usage verbatim: priced as our adapter's, size once."""
    usage = codex_response_usage(CODEX_DONE)
    assert usage.vendor == CODEX_DONE["usageMetadata"]["metadata"]
    assert (usage.input_tokens, usage.cache_write_tokens, usage.output_tokens) == (3, 10415, 116)
    luna = RoleModelConfig(name="luna", provider="openai", model="gpt-5.6-luna")
    # gpt-5.6-luna (OpenAI's page): input 0.20/M, output 1.20/M, a 30-minute write 1.25x input.
    assert _usd(luna, usage) == pytest.approx(3 * 0.2e-6 + 10415 * 0.25e-6 + 116 * 1.2e-6)
    # Without the raw object (a fork's thread, a rollout), Codex's breakdown is the same counts.
    plain = codex_response_usage({"usage": CODEX_DONE["usage"]})
    assert plain.model_dump(exclude={"vendor"}) == usage.model_dump(exclude={"vendor"})
    assert codex_breakdown_usage({"input_tokens": 10418, "cached_input_tokens": 0, "cache_write_input_tokens": 10415,
                                  "output_tokens": 116, "reasoning_output_tokens": 20}).cache_write_tokens == 10415
    assert _usd(luna, plain) == pytest.approx(_usd(luna, usage))


def test_a_usage_known_only_by_its_counts_is_priced_and_marked():
    cost = cost_for_call("r", TERRA, ModelUsage(input_tokens=232, cache_write_tokens=5244, output_tokens=137))
    assert cost.price_source == "litellm_counts"
    assert cost.total_cost_usd == pytest.approx(_usd(TERRA, _responses_usage(OPENAI_TURN1)))
    assert cost_for_call("r", TERRA, _responses_usage(OPENAI_TURN1)).price_source == "litellm"


def test_a_model_litellm_cannot_price_is_booked_unpriced_never_raised():
    cost = cost_for_call("r", RoleModelConfig(name="x", provider="openai", model="no-such-model-1"),
                         ModelUsage(input_tokens=10))
    assert (cost.price_source, cost.total_cost_usd) == ("unpriced", 0.0)
    assert "no-such-model-1" in cost.price_error


# ── the launch: the map taken, refused members, the record, a resume ─────────────────────────────


def _configure(tmp_path, monkeypatch, model: str = "gpt-5.6-terra") -> None:
    """A models.yaml with every required role on gpt-5.6-terra, the analyst on ``model``."""
    from auto_research.models.registry import REQUIRED_ROLES

    roles = {role: {"members": [{"name": f"{role}_m", "provider": "openai", "model": "gpt-5.6-terra"}]}
             for role in REQUIRED_ROLES}
    roles["analyst"] = {"members": [{"name": "analyst_m", "provider": "openai", "model": model}]}
    config = tmp_path / "cfg"
    config.mkdir(exist_ok=True)
    (config / "models.yaml").write_text(yaml.safe_dump({"roles": roles}), encoding="utf-8")
    monkeypatch.setenv("AUTO_RESEARCH_CONFIG_DIR", str(config))


async def _check() -> str | None:
    """The launch item as the checklist runs it (a warning: the launch goes on)."""
    try:
        await dict(build_default_preflight()._checks)["model_prices"]()
    except PreflightWarning as warning:
        return str(warning)
    return None


def test_the_launch_item_runs_before_any_model_call():
    names = build_default_preflight().names()
    assert names.index("model_prices") < names.index("member_media")


def test_the_launch_refuses_a_member_litellm_cannot_price(tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, model="no-such-model-2")

    async def go():
        install_cost_meter(run_id="r")
        return await _check()

    with pytest.raises(RuntimeError, match=rf"litellm {metadata.version('litellm')} cannot price openai/no-such-model-2"):
        asyncio.run(go())


def test_the_launch_binds_the_map_and_run_start_records_it(tmp_path, monkeypatch):
    from auto_research.graph.runtime import _recorded_prices

    _configure(tmp_path, monkeypatch)

    async def go():
        meter = install_cost_meter(run_id="r")
        warning = await _check()
        return meter, warning, _recorded_prices()

    meter, warning, recorded = asyncio.run(go())
    assert warning is None  # the bundled map, forced: litellm reports no fallback
    assert (meter.prices.litellm_version, meter.prices.source) == (metadata.version("litellm"), "local")
    assert meter.prices.source_revision and "gpt-5.6-terra" in meter.prices.entries
    assert recorded == {"prices": meter.prices.model_dump(mode="json")}


def test_a_resume_prices_at_the_map_its_launch_recorded(tmp_path, monkeypatch):
    """Every call is priced at its model's recorded entry, whatever litellm's own map holds now (an
    entry changed since, or one gaining a tier key the record lacks); litellm's map is left as it is."""
    _configure(tmp_path, monkeypatch)
    recorded = prices.loaded_map(prices.configured_members())
    changed = {key: value for key, value in recorded.entries["gpt-5.6-terra"].items() if "272k" not in key}
    changed["input_cost_per_token"] = 7e-6  # and no long-context tier: the record's whole entry rules
    recorded = recorded.model_copy(update={"entries": {"gpt-5.6-terra": changed}})
    held = dict(prices.litellm().model_cost["gpt-5.6-terra"])
    ledger = tmp_path / "monitor.jsonl"
    ledger.write_text(json.dumps({"run_id": "r", "sequence": 1, "event": "run.start", "team": "run",
                                  "data": {"prices": recorded.model_dump(mode="json")}}) + "\n")

    async def go():
        meter = install_cost_meter(run_id="r", monitor=RunMonitor(chatter=10, jsonl_path=ledger))
        assert meter.prices == recorded and not meter.unrecorded_prices
        warning = await _check()
        small = await meter.record_call("r", TERRA, ModelUsage(input_tokens=100_000))
        large = await meter.record_call("r", TERRA, ModelUsage(input_tokens=300_000))
        return warning, small.total_cost_usd, large.total_cost_usd

    warning, small, large = asyncio.run(go())
    assert warning is None and small == pytest.approx(0.7) and large == pytest.approx(2.1)
    assert prices.litellm().model_cost["gpt-5.6-terra"] == held


def test_a_resume_of_a_run_that_recorded_no_map_prices_at_the_map_now_with_a_warning(tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch)
    ledger = tmp_path / "monitor.jsonl"
    ledger.write_text(json.dumps({"run_id": "r", "sequence": 1, "event": "run.start", "team": "run",
                                  "data": {}}) + "\n")

    async def go():
        meter = install_cost_meter(run_id="r", monitor=RunMonitor(chatter=10, jsonl_path=ledger))
        assert meter.prices is None and meter.unrecorded_prices
        return meter, await _check()

    meter, warning = asyncio.run(go())
    assert "recorded no litellm price map" in warning and meter.prices is not None


# ── LangSmith: the same dollars ───────────────────────────────────────────────────────────────────


def test_langsmith_is_sent_the_ledgers_dollars_through_usage_metadata(monkeypatch):
    """``run.set(usage_metadata=…)`` with the token counts and ``input_cost``/``output_cost``/
    ``total_cost`` (LangSmith's documented path); the run tree is LangSmith's own class."""
    from langsmith.run_trees import RunTree

    from auto_research.models import ModelHandle
    from auto_research.observability import tracing

    run = RunTree(name="llm_call", run_type="llm")
    monkeypatch.setattr("langsmith.get_current_run_tree", lambda: run)

    class Provider:
        async def call(self, messages, config, **kwargs):
            return ModelResponse(content="ok", usage=_responses_usage(OPENAI_TURN1))

    async def go():
        meter = install_cost_meter(run_id="r", monitor=RunMonitor(chatter=10))
        await ModelHandle(role="analyst", config=TERRA, provider=Provider()).call(
            [{"role": "user", "content": "hi"}])
        return meter

    meter = asyncio.run(go())
    sent = run.extra["metadata"]["usage_metadata"]
    cost = cost_for_call("analyst", TERRA, _responses_usage(OPENAI_TURN1))
    assert sent == tracing.usage_metadata(cost)
    assert (sent["input_tokens"], sent["input_token_details"]) == (5476, {"cache_read": 0, "cache_creation": 5244})
    assert sent["total_cost"] == pytest.approx(meter.total_usd) == pytest.approx(0.015218)


def test_a_failed_attempt_reaches_langsmith_and_the_ledger_as_one_cost(monkeypatch):
    """An attempt that raised after billing (``billed_usage``) is priced once: LangSmith's run is set
    with it and the ledger books it, marked a failed attempt."""
    from langsmith.run_trees import RunTree

    from auto_research.models import ModelHandle

    run = RunTree(name="llm_call", run_type="llm")
    monkeypatch.setattr("langsmith.get_current_run_tree", lambda: run)

    class Refused(ValueError):
        pass

    class Provider:
        async def call(self, messages, config, **kwargs):
            exc = Refused("the answer did not parse")
            exc.billed_usage = _responses_usage(OPENAI_TURN1)
            raise exc

    async def go():
        monitor = RunMonitor(chatter=10)
        install_cost_meter(run_id="r", monitor=monitor)
        with pytest.raises(Refused):
            await ModelHandle(role="analyst", config=TERRA, provider=Provider()).call(
                [{"role": "user", "content": "hi"}])
        return [e.data for e in monitor.events if e.event == "cost.call"]

    (row,) = asyncio.run(go())
    assert row["failed_attempt"] and row["total_cost_usd"] == pytest.approx(0.015218)
    assert run.extra["metadata"]["usage_metadata"]["total_cost"] == pytest.approx(row["total_cost_usd"])

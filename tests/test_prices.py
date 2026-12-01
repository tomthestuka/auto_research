"""Model prices from aggregated online sources (user ruling 2026-11-30): the launch check fetches
models.dev and litellm's map over HTTP (a local server stands in for the two sites; the fetch,
cache and parsing are production's), records every member's rates on the ledger, and the meter books
each call at them; a resume books at what its launch recorded."""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

from auto_research.models import ModelUsage
from auto_research.models.types import RoleModelConfig
from auto_research.monitor import RunMonitor
from auto_research.observability import install_cost_meter, token_rates_for
from auto_research.observability import prices
from auto_research.preflight import PreflightWarning, build_default_preflight

pytestmark = pytest.mark.slow  # a local HTTP server stands in for the two sites


class _Sites:
    """The two price sites: each path answers its JSON body, or fails with a 500."""

    def __init__(self) -> None:
        self.bodies: dict[str, dict] = {"/models.dev": {}, "/litellm": {}}
        self.failing: set[str] = set()
        self.hits: list[str] = []


@pytest.fixture
def sites(tmp_path, monkeypatch):
    state = _Sites()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 — the stdlib's name
            state.hits.append(self.path)
            if self.path in state.failing or self.path not in state.bodies:
                self.send_response(500)
                self.end_headers()
                return
            body = json.dumps(state.bodies[self.path]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setattr(prices, "SOURCES", (("models.dev", f"{base}/models.dev"), ("litellm", f"{base}/litellm")))
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def _models_dev(provider: str, model: str, **cost: float) -> dict:
    return {provider: {"id": provider, "models": {model: {"id": model, "cost": cost}}}}


def _litellm(model: str, input: float, output: float, **extra: float) -> dict:
    return {model: {"input_cost_per_token": input / 1e6, "output_cost_per_token": output / 1e6, **extra}}


def _configure(tmp_path, monkeypatch, members: dict[str, tuple[str, str, dict]]) -> None:
    """A models.yaml with every required role; ``members`` overrides roles: role → (provider, model, priceMTk)."""
    from auto_research.models.registry import REQUIRED_ROLES

    roles = {role: {"members": [{"name": f"{role}_m", "provider": "openai", "model": "base-model",
                                 "priceMTk": {"input": 1.0, "output": 2.0}}]}
             for role in REQUIRED_ROLES}
    for role, (provider, model, price) in members.items():
        roles[role] = {"members": [{"name": f"{role}_m", "provider": provider, "model": model, "priceMTk": price}]}
    config = tmp_path / "cfg"
    config.mkdir(exist_ok=True)
    (config / "models.yaml").write_text(yaml.safe_dump({"roles": roles}), encoding="utf-8")
    monkeypatch.setenv("AUTO_RESEARCH_CONFIG_DIR", str(config))


def _launch_check():
    """The launch item as production registers it."""
    return dict(build_default_preflight()._checks)["model_prices"]


async def _check() -> str | None:
    """The launch item as the checklist runs it: a warning is the launch going on."""
    try:
        await _launch_check()()
    except PreflightWarning as warning:
        return str(warning)
    return None


def _run_check(monitor=None) -> tuple[object, str | None]:
    """Run the launch item under a run's meter; return the meter and the warning it raised, if any."""

    async def go():
        meter = install_cost_meter(run_id="r", monitor=monitor)
        return meter, await _check()

    return asyncio.run(go())


def test_the_launch_item_runs_before_any_model_call():
    names = build_default_preflight().names()
    assert names.index("model_prices") < names.index("member_media")


def test_models_dev_wins_and_each_copy_is_kept_with_its_url_and_fetch_time(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {"reviewer": ("openai", "gpt-x", {"input": 9.0, "output": 9.0})})
    sites.bodies["/models.dev"] = _models_dev("openai", "gpt-x", input=4, output=20, cache_read=0.4, cache_write=5)
    sites.bodies["/litellm"] = _litellm("gpt-x", 4.1, 20.5)  # within 5%: no warning
    meter, warning = _run_check()
    assert warning is None or "gpt-x" not in warning
    price = meter.prices.lookup("openai", "gpt-x")
    assert (price.source, price.input, price.output, price.cache_read, price.cache_write) == (
        "models.dev", 4, 20, 0.4, 5)
    assert price.members == ["reviewer/reviewer_m"] and price.fetched_at
    for name, path in (("models.dev", "/models.dev"), ("litellm", "/litellm")):
        meta = json.loads((prices.cache_dir() / f"{name}.meta.json").read_text())
        assert meta["url"].endswith(path) and datetime.fromisoformat(meta["fetched_at"])
        assert meter.prices.sources[name].fresh


def test_litellm_prices_what_models_dev_lacks_and_config_what_neither_prices(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {
        "reviewer": ("openai", "only-litellm", {"input": 9.0, "output": 9.0}),
        "analyst_lead": ("openai", "rate-less", {"input": 0.32, "output": 1.28}),
        "analyst_worker": ("openai", "nowhere", {"input": 3.0, "output": 6.0}),
    })
    sites.bodies["/models.dev"] = {**_models_dev("openai", "rate-less", input=0, output=0)}
    sites.bodies["/litellm"] = {**_litellm("only-litellm", 1.0, 2.0),
                                **_litellm("rate-less", 0.0, 0.0)}  # a known id with no rates is absent
    meter, warning = _run_check()
    first = meter.prices.lookup("openai", "only-litellm")
    assert (first.source, first.input, first.output, first.cache_read, first.cache_write) == (
        "litellm", 1.0, 2.0, 0.1, 1.25)  # cache rates the source omits are derived from input
    for model, rates in (("rate-less", (0.32, 1.28)), ("nowhere", (3.0, 6.0))):
        price = meter.prices.lookup("openai", model)
        assert (price.source, price.input, price.output, price.fetched_at) == ("config", *rates, None)
        assert f"openai/{model}" in warning and "no source prices it" in warning


def test_sources_disagreeing_by_more_than_five_percent_warn_naming_both(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {"reviewer": ("openai", "drift", {}), "analyst_lead": ("openai", "close", {})})
    sites.bodies["/models.dev"] = {"openai": {"models": {
        "drift": {"cost": {"input": 2.0, "output": 12.0, "cache_read": 0.2}},
        "close": {"cost": {"input": 2.0, "output": 12.0}}}}}
    sites.bodies["/litellm"] = {**_litellm("drift", 2.0, 13.0, cache_read_input_token_cost=0.5 / 1e6),
                                **_litellm("close", 2.09, 12.5)}
    meter, warning = _run_check()
    assert "openai/drift: output is 12 per MTok on models.dev (booked) and 13 on litellm" in warning
    assert "openai/drift: cache_read is 0.2 per MTok on models.dev (booked) and 0.5 on litellm" in warning
    assert "openai/drift: input" not in warning and "openai/close" not in warning
    assert meter.prices.lookup("openai", "drift").output == 12.0  # a warning, never a change of source


def test_a_provider_priced_by_time_of_day_books_the_highest_rate_without_a_warning(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {"coder": ("deepseek", "flash", {})})
    sites.bodies["/models.dev"] = _models_dev("deepseek", "flash", input=0.15, output=0.6, cache_read=0.003)
    sites.bodies["/litellm"] = _litellm("flash", 0.3, 1.2, cache_read_input_token_cost=0.006 / 1e6,
                                        cache_creation_input_token_cost=0.0)  # stated: not charged
    meter, warning = _run_check()
    price = meter.prices.lookup("deepseek", "flash")
    assert (price.source, price.input, price.output, price.cache_read, price.cache_write) == (
        "models.dev+litellm", 0.3, 1.2, 0.006, 0.0)
    assert warning is None or "deepseek/flash" not in warning
    assert any("deepseek prices by time of day" in note and "not cross-checked" in note for note in meter.prices.notes)


def test_a_failed_fetch_uses_the_cached_copy_and_says_how_old_it_is(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {"reviewer": ("openai", "gpt-x", {"input": 9.0, "output": 9.0})})
    sites.bodies["/models.dev"] = _models_dev("openai", "gpt-x", input=4, output=20)
    sites.bodies["/litellm"] = _litellm("gpt-x", 4, 20)
    _run_check()
    meta_path = prices.cache_dir() / "models.dev.meta.json"
    meta = json.loads(meta_path.read_text())
    meta["fetched_at"] = (datetime.now(UTC) - timedelta(days=3, hours=1)).isoformat(timespec="seconds")
    meta_path.write_text(json.dumps(meta))
    sites.bodies["/models.dev"] = _models_dev("openai", "gpt-x", input=7, output=30)  # never read: the site fails
    sites.failing = {"/models.dev"}
    meter, warning = _run_check()
    price = meter.prices.lookup("openai", "gpt-x")
    assert (price.source, price.input, price.fetched_at) == ("models.dev", 4, meta["fetched_at"])
    assert not meter.prices.sources["models.dev"].fresh
    assert f"models.dev: fetching {prices.SOURCES[0][1]} failed" in warning and "(3 day(s) old)" in warning


def test_a_peak_priced_model_only_one_source_prices_is_warned(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {"coder": ("deepseek", "flash", {})})
    sites.bodies["/models.dev"] = _models_dev("deepseek", "flash", input=0.15, output=0.6)
    sites.bodies["/litellm"] = _litellm("other", 1.0, 2.0)
    meter, warning = _run_check()
    assert meter.prices.lookup("deepseek", "flash").input == 0.15
    assert "deepseek/flash: priced by time of day and only models.dev prices it" in warning


def test_an_entry_missing_input_or_output_is_absent(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {"reviewer": ("openai", "half", {})})
    sites.bodies["/models.dev"] = _models_dev("openai", "half", input=3.0)
    sites.bodies["/litellm"] = _litellm("half", 3.0, 15.0)
    meter, _ = _run_check()
    price = meter.prices.lookup("openai", "half")
    assert (price.source, price.output) == ("litellm", 15.0)


def test_an_error_body_never_replaces_the_cached_copy(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {"reviewer": ("openai", "gpt-x", {})})
    sites.bodies["/models.dev"] = _models_dev("openai", "gpt-x", input=4, output=20)
    _run_check()
    sites.bodies["/models.dev"] = {"error": {"message": "rate limited"}}
    meter, warning = _run_check()
    assert meter.prices.lookup("openai", "gpt-x").input == 4 and not meter.prices.sources["models.dev"].fresh
    assert "the response is not a models.dev price list" in warning
    assert json.loads((prices.cache_dir() / "models.dev.json").read_text())["openai"]["models"]["gpt-x"]


def test_with_no_copy_a_failed_source_is_skipped_and_both_failing_falls_to_config(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {"reviewer": ("openai", "gpt-x", {"input": 9.0, "output": 9.0})})
    sites.bodies["/litellm"] = _litellm("gpt-x", 4, 20)
    sites.failing = {"/models.dev"}
    meter, warning = _run_check()
    assert meter.prices.lookup("openai", "gpt-x").source == "litellm"
    assert "no cached copy exists" in warning and "models.dev" not in meter.prices.sources
    sites.failing = {"/litellm"}  # litellm now has a copy; models.dev still none
    sites.bodies["/litellm"] = {}
    meter, warning = _run_check()
    assert meter.prices.lookup("openai", "gpt-x").source == "litellm"  # from the copy
    (prices.cache_dir() / "litellm.meta.json").unlink()
    meter, warning = _run_check()
    price = meter.prices.lookup("openai", "gpt-x")
    assert (price.source, price.input) == ("config", 9.0) and "no source prices it" in warning


def test_the_meter_books_at_the_recorded_rates_and_a_resume_never_refetches(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {"reviewer": ("openai", "gpt-x", {"input": 9.0, "output": 9.0})})
    sites.bodies["/models.dev"] = _models_dev("openai", "gpt-x", input=4, output=20, cache_read=0.4, cache_write=5)
    sites.bodies["/litellm"] = _litellm("gpt-x", 4, 20)
    ledger = tmp_path / "monitor.jsonl"
    member = RoleModelConfig(name="reviewer_m", provider="openai", model="gpt-x", priceMTk={"input": 9.0, "output": 9.0})
    usage = ModelUsage(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_tokens=1_000_000,
                       cache_write_tokens=1_000_000)

    async def launch():
        monitor = RunMonitor(chatter=10, jsonl_path=ledger, run_id="r")
        meter = install_cost_meter(run_id="r", monitor=monitor)
        await _check()
        await monitor.record("run", "run.start", level=1, summary="started", data={})
        cost = await meter.record_call("reviewer", member, usage)
        return monitor, cost

    monitor, cost = asyncio.run(launch())
    recorded = [e for e in monitor.events if e.event == prices.PRICES_EVENT]
    assert len(recorded) == 1 and prices.PriceBook.model_validate(recorded[0].data).lookup("openai", "gpt-x").input == 4
    assert (cost.total_cost_usd, cost.price_source) == (pytest.approx(29.4), "models.dev")

    # The sites now say otherwise and another launch kept their copies: a resume books at what its
    # launch recorded, fetching nothing.
    sites.bodies["/models.dev"] = _models_dev("openai", "gpt-x", input=40, output=200)
    prices.load_sources(fetch=True)
    assert token_rates_for(member).input == pytest.approx(40 / 1e6)  # outside the run: the newer copy
    hits = len(sites.hits)

    async def resume():
        monitor = RunMonitor(chatter=10, jsonl_path=ledger, run_id="r")
        meter = install_cost_meter(run_id="r", monitor=monitor)
        assert await _check() is None  # nothing resolved, so nothing to warn about
        return monitor, meter, await meter.record_call("reviewer", member, usage)

    monitor, meter, cost = asyncio.run(resume())
    assert len(sites.hits) == hits and not [e for e in monitor.events if e.event == prices.PRICES_EVENT]
    assert (cost.total_cost_usd, cost.price_source) == (pytest.approx(29.4), "models.dev")
    assert meter.total_usd == pytest.approx(58.8)


def test_a_launch_that_never_started_resolves_its_prices_afresh(sites, tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, {"reviewer": ("openai", "gpt-x", {})})
    sites.bodies["/models.dev"] = _models_dev("openai", "gpt-x", input=4, output=20)
    ledger = tmp_path / "monitor.jsonl"
    _run_check(RunMonitor(chatter=10, jsonl_path=ledger, run_id="r"))  # refused before run.start
    sites.bodies["/models.dev"] = _models_dev("openai", "gpt-x", input=5, output=20)
    meter, _ = _run_check(RunMonitor(chatter=10, jsonl_path=ledger, run_id="r"))
    assert meter.prices.lookup("openai", "gpt-x").input == 5


def test_outside_a_run_rates_come_from_the_cached_copies_then_config(sites, tmp_path, monkeypatch):
    member = RoleModelConfig(name="m", provider="openai", model="gpt-x", priceMTk={"input": 9.0, "output": 9.0})
    hits = len(sites.hits)
    assert token_rates_for(member).source == "config"  # nothing cached in this data dir, nothing fetched
    assert len(sites.hits) == hits

"""Live: the launch item fetches models.dev and litellm's map for the configured members (free, no
key) and prices each from a source; the resolved book is written under ``logs/dev/prices/``."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest

from auto_research.monitor import RunMonitor
from auto_research.observability import install_cost_meter, prices
from auto_research.preflight import PreflightWarning, build_default_preflight

pytestmark = pytest.mark.live

LOGS = Path(__file__).resolve().parents[1] / "logs" / "dev" / "prices"


def test_both_sources_price_every_configured_member(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))

    async def launch():
        meter = install_cost_meter(run_id="live-prices",
                                   monitor=RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl"))
        warning = None
        try:
            await dict(build_default_preflight()._checks)["model_prices"]()
        except PreflightWarning as exc:
            warning = str(exc)
        return meter.prices, warning

    book, warning = asyncio.run(launch())
    LOGS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (LOGS / f"{stamp}.json").write_text(json.dumps(book.model_dump(mode="json"), indent=1), encoding="utf-8")
    lines = [f"# Model prices {stamp}", "", book.summary(), "", "| model | source | in | out | cache read | cache write |",
             "|---|---|---|---|---|---|"]
    lines += [f"| {p.provider}/{p.model} | {p.source} | {p.input:g} | {p.output:g} | {p.cache_read:g} | "
              f"{p.cache_write:g} |" for p in book.prices]
    lines += ["", "Warnings:", *[f"- {w}" for w in book.warnings]]
    (LOGS / f"{stamp}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))

    assert set(book.sources) == {name for name, _ in prices.SOURCES}
    assert all(copy.fresh for copy in book.sources.values()), warning
    assert [p for p in book.prices if p.source == "config"] == [], warning

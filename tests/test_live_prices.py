"""Live: litellm loads its live price map (free, no key) and prices every configured member; the launch
item binds it, as ``run.start`` records it. The map's identity and the members' entries are written
under ``logs/dev/prices/``. Runs in a fresh interpreter: the suite forces litellm's bundled map
(``tests/conftest.py``), a switch litellm reads once, at its import."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

pytestmark = pytest.mark.live

LOGS = Path(__file__).resolve().parents[1] / "logs" / "dev" / "prices"

_LAUNCH = """
import asyncio, os
os.environ.pop("LITELLM_LOCAL_MODEL_COST_MAP", None)
from auto_research.observability import install_cost_meter
from auto_research.preflight import PreflightWarning, build_default_preflight

async def launch():
    meter = install_cost_meter(run_id="live-prices")
    warning = None
    try:
        await dict(build_default_preflight()._checks)["model_prices"]()
    except PreflightWarning as exc:
        warning = str(exc)
    return meter.prices.model_dump(mode="json"), warning

prices, warning = asyncio.run(launch())
out = {"prices": prices, "warning": warning}
"""


def test_litellm_s_live_map_prices_every_configured_member(tmp_path):
    from tests.fresh_interpreter import run_blocks

    (result,) = run_blocks([_LAUNCH], cwd=tmp_path)
    prices = result["prices"]
    LOGS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (LOGS / f"{stamp}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in prices.items() if k != "entries"}, indent=1), sorted(prices["entries"]))
    assert prices["source"] == "remote" and prices["source_revision"], result["warning"]
    assert result["warning"] is None

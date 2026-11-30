"""Live probe (one paid call, cents): Anthropic accepts the request of a worker holding the coding
pipeline grant, whose first call was refused live (LV6, 2026-11-30: "26 parameters with type arrays or
anyOf ... limit: 16").

The worker's tool set is built through production's wiring (a run of ``tests.invariants.drivers`` whose
worker seat holds the grant: ``author_chain``, ``spawn``, ``regrant``, its report tools and
``turn_end``), as its provider adapter received them; the same definitions go once, through the
configured worker member's ``ModelHandle``, to Anthropic with a tiny prompt and a small output cap.
The assertion is that the call returns (a 400 raises); its usage and cost land under
``logs/dev/schema-limits/``.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from dotenv import load_dotenv

from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

load_dotenv()


def test_anthropic_accepts_a_granted_workers_whole_tool_set(tmp_path):
    from auto_research.models import load_registry
    from auto_research.models.schema_limits import counts
    from auto_research.models.types import ModelHandle, ModelMessage
    from auto_research.observability.costs import cost_for_call
    from tests.test_schema_limits import _run_requests

    sent = asyncio.run(_run_requests(tmp_path, "worker"))
    definitions = next(s.definitions for s in sent if s.schema is None and "author_chain" in s.tools)
    names = {d["name"] for d in definitions}
    assert {"author_chain", "spawn", "regrant", "turn_end"} <= names, sorted(names)

    member = load_registry().resolve("analyst_worker").handles[0]
    if member.config.provider != "anthropic":
        pytest.skip(f"the worker's first member is on {member.config.provider}, not anthropic")
    config = member.config.model_copy(update={"parameters": {"max_tokens": 32}})
    handle = ModelHandle(role=member.role, config=config, provider=member.provider)
    response = asyncio.run(handle.call(
        [ModelMessage(role="user", content="Reply with the single word ok, calling no tool.")],
        tools=definitions,
    ))
    cost = cost_for_call(member.role, config, response.usage)
    record = {"model": config.model, "tools": sorted(names), "counts": counts("anthropic", definitions),
              "stop": response.stop, "usage": response.usage.model_dump(mode="json"),
              "cost_usd": cost.total_cost_usd}
    path = dev_log_path("schema-limits", "granted_worker_probe", ".jsonl")
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    path.with_suffix(".md").write_text(
        f"# Granted worker's tool set on {config.model}\n\n- accepted, stop `{response.stop}`\n"
        f"- {len(names)} tools; counts {record['counts']}\n- usage {record['usage']}\n"
        f"- cost ${cost.total_cost_usd:.4f}\n", encoding="utf-8")
    assert response.stop is not None

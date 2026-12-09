"""Opt-in live checks for configured model strings.

Run with:
    pytest tests/test_live_models.py --live
"""

import asyncio
import json

import pytest

from auto_research.models import ModelMessage, load_registry
from tests.dev_logs import dev_log_path


pytestmark = pytest.mark.live


def _unique_handles():
    seen = set()
    registry = load_registry()
    for role in sorted(registry.config.roles):
        group = registry.resolve(role)
        for handle in group.handles:
            # A member another agent runtime drives (the coder on openai-codex) is never called through our
            # adapter: its parameters are that runtime's (``model_reasoning_effort``), checked by the coder cells.
            if getattr(handle.config, "runtime", None) not in (None, "auto_research"):
                continue
            key = (
                handle.config.provider,
                handle.config.model,
                json.dumps(handle.config.parameters, sort_keys=True),
            )
            if key in seen:
                continue
            seen.add(key)
            yield handle


def test_configured_models_accept_minimal_call():
    log_path = dev_log_path("step-2", "live_models", ".jsonl")
    prompt = [
        ModelMessage(
            role="user",
            content="Reply with only the exact model string you are running as.",
        )
    ]

    async def run_all():
        results = []
        failures = []
        for handle in _unique_handles():
            print(f"checking {handle.config.provider}:{handle.config.model}", flush=True)
            try:
                response = await asyncio.wait_for(handle.call(prompt), timeout=45)
            except Exception as exc:
                failures.append((handle.config.provider, handle.config.model, repr(exc)))
                continue
            served_model = getattr(response.raw, "model", None)
            row = {
                "provider": handle.config.provider,
                "model": handle.config.model,
                "raw_model": served_model,
                "text": response.content,
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
            }
            results.append((handle.config.provider, handle.config.model, response.content))
            with log_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, sort_keys=True))
                stream.write("\n")
            print(
                f"ok {handle.config.provider}:{handle.config.model}"
                f" raw.model={served_model!r} text={response.content!r}",
                flush=True,
            )
        return results, failures

    results, failures = asyncio.run(run_all())

    assert results
    for provider, model, content in results:
        assert content.strip(), f"{provider}:{model} returned an empty response"
    assert not failures, "\n".join(f"{provider}:{model} failed with {error}" for provider, model, error in failures)
    print(f"wrote dev log {log_path}", flush=True)

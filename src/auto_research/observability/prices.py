"""Which litellm price map prices a run (user rulings 2026-12-02: billing belongs to an external
service; pricing relies on litellm alone, with no price arithmetic of ours).

litellm loads its own map at import (its live map from GitHub, or, when that fails or
``LITELLM_LOCAL_MODEL_COST_MAP`` is set, the map bundled with the pinned version). At launch
(:func:`check_model_prices`, a no-LLM preflight item, before the one paid check) the run takes what
litellm loaded: a :class:`PriceMap` naming litellm's version, the map's source, URL and revision
(litellm's own ``get_model_cost_map_source_info``), and, inline, the map entries of every
configured model. A configured member litellm cannot price is refused there, naming it and
litellm's version. The map is bound to the run's cost meter and recorded on ``run.start``
(``prices``); a resume binds the recorded one. Every call of the run is priced at its model's
recorded entry, handed to litellm's ``cost_per_token`` as the model's information
(``requested_model_info_override``), so neither a resume nor litellm's own reload of its map
mid-run (it retries a failed fetch on a thread of its own) changes a price, and nothing is written
into litellm's map.

The litellm functions relied on, documented: ``cost_per_token``, ``model_cost``; undocumented
(held by the version pin and ``tests/test_litellm_pricing.py``): ``cost_per_token``'s
``requested_model_info_override``, ``get_model_cost_map_source_info`` and the three usage
transformers ``observability.costs`` calls.
"""

from __future__ import annotations

import os
from importlib import metadata
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

#: Our provider name → litellm's ``custom_llm_provider``, where they differ.
LITELLM_PROVIDER = {"google": "gemini"}


class PriceMap(BaseModel):
    """The litellm price map a run is priced at: what ``run.start`` records as ``prices``."""

    model_config = ConfigDict(extra="forbid")

    litellm_version: str
    source: str  # "remote" (litellm's live map) or "local" (the map bundled with the version)
    url: str | None = None
    source_revision: str | None = None  # litellm's git blob id of the loaded map's bytes
    etag: str | None = None
    loaded_at: str | None = None
    fallback_reason: str | None = None  # why litellm fell back to its bundled map
    entries: dict[str, dict[str, Any]] = Field(default_factory=dict)
    """The map's entries of every configured model, under the keys litellm reads for it."""

    def entry_for(self, provider: str, model: str) -> tuple[str, dict[str, Any]] | None:
        """The recorded entry litellm would read for (provider, model), with its key: the
        provider-prefixed key first, as ``cost_per_token`` looks them up; ``None`` when the map
        records none."""
        for key in (f"{provider_of(provider)}/{model}", model):
            if key in self.entries:
                return key, self.entries[key]
        return None

    def summary(self) -> str:
        where = self.url or "the map bundled with this version"
        revision = f" revision {self.source_revision[:12]}" if self.source_revision else ""
        return (f"Priced by litellm {self.litellm_version} ({self.source}: {where}{revision}); "
                f"{len(self.entries)} map entries recorded")


def litellm() -> Any:
    """The ``litellm`` module, imported once. Its import loads a ``.env`` from wherever it finds one
    unless its mode is PRODUCTION (``litellm._process_defaults.apply_process_defaults``); our keys
    are loaded by ``env.py`` alone (user ruling 2026-12-02)."""
    os.environ["LITELLM_MODE"] = "PRODUCTION"
    import litellm as module  # heavy: imported on first use

    return module


def provider_of(provider: str) -> str:
    """litellm's ``custom_llm_provider`` for one of our provider names."""
    return LITELLM_PROVIDER.get(provider, provider)


def map_keys(provider: str, model: str) -> list[str]:
    """The keys litellm reads for (provider, model) that its map holds, most specific first
    (``cost_per_token`` tries ``<provider>/<model>``, then ``<model>``)."""
    held = litellm().model_cost
    return [key for key in (f"{provider_of(provider)}/{model}", model) if key in held]


def per_million(provider: str, model: str) -> tuple[float, float]:
    """litellm's input and output price of the model, USD per million tokens (at a small prompt,
    below any long-context tier; at the hour it is asked, for a provider priced by time of day).
    Raises when litellm cannot price it."""
    prompt, completion = litellm().cost_per_token(
        model=model, custom_llm_provider=provider_of(provider), prompt_tokens=1000, completion_tokens=1000)
    return prompt * 1000, completion * 1000


def price_problem(member: Any) -> str | None:
    """Why litellm cannot price ``member`` (a ``RoleModelConfig``), or ``None``."""
    try:
        prompt, completion = per_million(member.provider, member.model)
    except Exception as exc:  # noqa: BLE001 — any refusal of litellm's is the member's problem
        return f"{member.provider}/{member.model}: {type(exc).__name__}: {str(exc)[:200]}"
    if not (prompt > 0 and completion > 0):
        return f"{member.provider}/{member.model}: litellm's map prices it at $0"
    return None


def loaded_map(members: list[Any]) -> PriceMap:
    """The map litellm loaded, with the entries of ``members`` (``RoleModelConfig``s)."""
    from litellm.litellm_core_utils.get_model_cost_map import get_model_cost_map_source_info

    held = litellm().model_cost
    info = get_model_cost_map_source_info()
    entries = {key: dict(held[key]) for member in members for key in map_keys(member.provider, member.model)}
    return PriceMap(litellm_version=metadata.version("litellm"), source=str(info.get("source")),
                    url=info.get("url"), source_revision=info.get("source_revision"), etag=info.get("etag"),
                    loaded_at=info.get("loaded_at"), fallback_reason=info.get("fallback_reason"),
                    entries=entries)


def configured_members() -> list[Any]:
    """Every member ``models.yaml`` configures."""
    from auto_research.models.registry import load_registry

    return [member for _, group in sorted(load_registry().config.roles.items()) for member in group.members]


async def check_model_prices() -> None:
    """Launch preflight: take the map litellm loaded, refuse a configured member it cannot price,
    bind the map to the run's meter (``run.start`` records it). A resume's meter already holds what
    its launch recorded. A map litellm fell back to, and a resumed run whose launch recorded none
    (one launched before 2026-12-02), are warnings."""
    import asyncio

    from auto_research.observability.costs import current_cost_meter
    from auto_research.preflight import PreflightWarning

    meter = current_cost_meter()
    if meter is not None and meter.prices is not None:
        return  # a resume: the prices its launch recorded
    members = configured_members()
    # In a thread: litellm's first import fetches its map (a /stop still lands meanwhile).
    prices = await asyncio.to_thread(loaded_map, members)
    problems = [problem for member in members if (problem := price_problem(member)) is not None]
    if problems:
        raise RuntimeError(f"litellm {prices.litellm_version} cannot price "
                               + "; ".join(dict.fromkeys(problems)))
    warnings = []
    if meter is not None:
        meter.prices = prices
        if meter.unrecorded_prices:
            warnings.append("this run's launch recorded no litellm price map; it is priced at the map "
                            f"loaded now ({prices.summary()})")
    if prices.source != "remote" and prices.fallback_reason:
        warnings.append(f"litellm could not load its live price map ({prices.fallback_reason}); "
                        f"the run is priced at the map bundled with litellm {prices.litellm_version}")
    if warnings:
        raise PreflightWarning("; ".join(warnings))


__all__ = ["LITELLM_PROVIDER", "PriceMap", "check_model_prices", "configured_members", "litellm",
           "loaded_map", "map_keys", "per_million", "price_problem", "provider_of"]

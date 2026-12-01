"""Model prices from aggregated online sources, resolved once per run (user ruling 2026-11-30).

Two public price lists, fetched at launch in the no-LLM checks (``check_model_prices``, before the
one paid check), each kept in the data dir with its URL and fetch time:

1. models.dev (:data:`SOURCES` first), provider-keyed, USD per million tokens;
2. litellm's live map (the file litellm itself fetches), per-token rates;

and ``config/models.yaml`` ``priceMTk`` last, for a member neither source prices. A failed fetch
uses the newest cached copy and says how old it is; with none, that source is absent. Every member's
resolved rates, with their source and its fetch time, are recorded once on the ledger
(:data:`PRICES_EVENT`) and bound to the run's cost meter, which books every call at them; a resume
binds what its launch recorded and never fetches (``CostMeter.seed_from_ledger``). When both sources
price a model and differ by more than :data:`DISAGREEMENT` on a rate both state, the launch warns,
naming both values. A provider priced by time of day (:data:`PEAK_PRICED`) books the highest rate
its sources give and is not cross-checked, since its sources list different hours.

Outside a run (a probe script, an isolated test) nothing is fetched: rates come from the cached
copies, then ``priceMTk``.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from auto_research.env import runtime_data_dir

#: The price sources in priority order: (name, URL).
SOURCES: tuple[tuple[str, str], ...] = (
    ("models.dev", "https://models.dev/api.json"),
    ("litellm", "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"),
)
#: The ledger event recording the run's resolved prices.
PRICES_EVENT = "cost.prices"
#: Relative difference between the two sources above which the launch warns.
DISAGREEMENT = 0.05
FETCH_TIMEOUT_S = 60
#: Providers whose price depends on the time of day, each with its pricing page: booked at the highest
#: rate their sources give (models.dev lists DeepSeek's off-peak rates, litellm its peak ones), so a
#: call is never booked below what it cost (main's ruling 2026-11-30).
PEAK_PRICED: dict[str, str] = {"deepseek": "https://api-docs.deepseek.com/quick_start/pricing"}
#: Our provider name → models.dev's provider key, where they differ.
MODELS_DEV_PROVIDER = {"dashscope": "alibaba"}
RATES = ("input", "output", "cache_read", "cache_write")


class SourceCopy(BaseModel):
    """The copy of one source a run's prices come from."""

    model_config = ConfigDict(extra="forbid")

    url: str
    fetched_at: str  # UTC ISO time the copy was fetched
    fresh: bool  # fetched at this launch (False: an older cached copy, the fetch having failed)


class ModelPrice(BaseModel):
    """One model's booked rates, USD per million tokens, with where they came from."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    members: list[str]  # "<role>/<member>" naming it in models.yaml
    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(ge=0)
    cache_write: float = Field(ge=0)
    source: str  # "models.dev", "litellm", "config", or "models.dev+litellm" (highest of both)
    fetched_at: str | None = None  # the source copy's fetch time; None for config


class PriceBook(BaseModel):
    """A run's resolved prices: what its meter books every call at (the ``cost.prices`` payload)."""

    model_config = ConfigDict(extra="forbid")

    prices: list[ModelPrice] = Field(default_factory=list)
    sources: dict[str, SourceCopy] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    def lookup(self, provider: str, model: str) -> ModelPrice | None:
        """The booked price of ``provider``/``model``, or ``None`` when the book holds none."""
        return next((p for p in self.prices if p.provider == provider and p.model == model), None)

    def summary(self) -> str:
        """One line for the ledger: how many models each source priced, and the notes."""
        counts: dict[str, int] = {}
        for price in self.prices:
            counts[price.source] = counts.get(price.source, 0) + 1
        dated = []
        for name, count in counts.items():
            copy = self.sources.get(name.split("+")[0])
            dated.append(f"{count} from {name}" + (f" (fetched {copy.fetched_at[:10]})" if copy else ""))
        return "Model prices: " + ", ".join(dated) + "".join(f"; {note}" for note in self.notes)


# ── the sources: fetch, cache, read ───────────────────────────────────────────


def cache_dir() -> Path:
    """Where the sources' copies are kept: ``<runtime_dir>/prices/``."""
    return runtime_data_dir() / "prices"


def _paths(name: str) -> tuple[Path, Path]:
    folder = cache_dir()
    return folder / f"{name}.json", folder / f"{name}.meta.json"


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _shaped(name: str, data: Any) -> bool:
    """``data`` is a price list of ``name``'s shape (models.dev: providers holding ``models``; litellm:
    entries holding per-token rates), so an error body never replaces a good copy."""
    if not isinstance(data, dict):
        return False
    key = "models" if name == "models.dev" else "input_cost_per_token"
    return any(isinstance(entry, dict) and key in entry for entry in data.values())


def _fetch(name: str, url: str) -> tuple[dict[str, Any], SourceCopy]:
    """GET ``url``, parse it, and keep it as ``name``'s cached copy. Raises on any failure."""
    request = urllib.request.Request(url, headers={"User-Agent": "auto_research-prices"})
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_S) as response:  # noqa: S310 — fixed https URLs
        body = response.read()
    data = json.loads(body)
    if not _shaped(name, data):
        raise ValueError(f"the response is not a {name} price list")
    copy = SourceCopy(url=url, fetched_at=datetime.now(UTC).isoformat(timespec="seconds"), fresh=True)
    body_path, meta_path = _paths(name)
    _write_atomic(body_path, body)  # the body first: a copy is read only through its meta
    _write_atomic(meta_path, json.dumps(copy.model_dump(exclude={"fresh"})).encode())
    return data, copy


def _cached(name: str) -> tuple[dict[str, Any], SourceCopy] | None:
    """``name``'s newest cached copy, or ``None`` when there is none (or it does not read)."""
    body_path, meta_path = _paths(name)
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        data = json.loads(body_path.read_bytes())
    except (OSError, ValueError):
        return None
    if not _shaped(name, data) or not isinstance(meta, dict):
        return None
    try:
        return data, SourceCopy(url=str(meta["url"]), fetched_at=str(meta["fetched_at"]), fresh=False)
    except (KeyError, ValueError):
        return None


def _age(fetched_at: str) -> str:
    try:
        seconds = (datetime.now(UTC) - datetime.fromisoformat(fetched_at)).total_seconds()
    except ValueError:
        return "of unknown age"
    days = seconds / 86400
    return f"{days:.0f} day(s) old" if days >= 1 else f"{seconds / 3600:.0f} hour(s) old"


def _try_fetch(source: tuple[str, str]) -> tuple[dict[str, Any], SourceCopy] | str:
    """:func:`_fetch`, or the failure as text (any failure falls back to the cached copy)."""
    try:
        return _fetch(*source)
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"


def load_sources(*, fetch: bool) -> tuple[dict[str, tuple[dict[str, Any], SourceCopy]], list[str]]:
    """Each source's data and copy, in :data:`SOURCES` order, and the warnings.

    ``fetch``: fetch each source (a launch); a failed fetch falls back to the cached copy, warned
    with its age. Without ``fetch`` only the cached copies are read, silently."""
    loaded: dict[str, tuple[dict[str, Any], SourceCopy]] = {}
    warnings: list[str] = []
    fetched: dict[str, Any] = {}
    if fetch:  # the sources at once, so a slow one costs one timeout, not one each
        with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
            for (name, _), result in zip(SOURCES, pool.map(_try_fetch, SOURCES), strict=True):
                fetched[name] = result
    for name, url in SOURCES:
        error = None
        if fetch:
            if not isinstance(fetched[name], str):
                loaded[name] = fetched[name]
                continue
            error = fetched[name]
        cached = _cached(name)
        if cached is not None:
            loaded[name] = cached
            if error is not None:
                warnings.append(f"{name}: fetching {url} failed ({error}); using the copy fetched "
                                f"{cached[1].fetched_at} ({_age(cached[1].fetched_at)})")
        elif error is not None:
            warnings.append(f"{name}: fetching {url} failed ({error}) and no cached copy exists; "
                            "the source is not used")
    return loaded, warnings


# ── one source's rates for a model ────────────────────────────────────────────


def litellm_candidates(provider: str, model: str) -> list[str]:
    """Candidate litellm map keys for a (provider, model), most specific first: the native key
    carries no provider prefix (``gpt-5.6-sol``), so regional and reseller rows are never read."""
    keys = [model, f"{provider}/{model}"]
    if provider == "google":
        keys.append(f"gemini/{model}")
    return keys


def _rate(value: Any) -> float | None:
    """A stated rate (zero included: a cache rate of 0 is not charged), or ``None`` when not stated."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def source_rates(name: str, data: dict[str, Any], provider: str, model: str) -> dict[str, float] | None:
    """The rates ``name``'s data states for the model, USD per million tokens (only those it
    states), or ``None`` unless it prices both input and output above zero: a known id carrying no
    rates (or only one of the two) would book tokens at zero and shadow the next source."""
    stated: dict[str, float | None]
    if name == "models.dev":
        entry = (((data.get(MODELS_DEV_PROVIDER.get(provider, provider)) or {}).get("models") or {})
                 .get(model) or {})
        cost = entry.get("cost") or {}
        stated = {rate: _rate(cost.get(rate)) for rate in RATES}
    else:
        entry = next((data[key] for key in litellm_candidates(provider, model) if isinstance(data.get(key), dict)), {})
        per_token = {"input": entry.get("input_cost_per_token"), "output": entry.get("output_cost_per_token"),
                     "cache_read": entry.get("cache_read_input_token_cost"),
                     "cache_write": entry.get("cache_creation_input_token_cost")}
        stated = {rate: (None if (v := _rate(value)) is None else round(v * 1_000_000, 9))
                  for rate, value in per_token.items()}
    if not (stated["input"] and stated["output"]):
        return None
    return {rate: value for rate, value in stated.items() if value is not None}


def _complete(rates: dict[str, float]) -> dict[str, float]:
    """All four rates: a cache rate not stated is derived from input (0.1x read, 1.25x write)."""
    base = rates.get("input", 0.0)
    return {"input": base, "output": rates.get("output", 0.0),
            "cache_read": rates.get("cache_read", base * 0.1), "cache_write": rates.get("cache_write", base * 1.25)}


def config_rates(price_mtk: dict[str, float]) -> dict[str, float]:
    """A member's ``priceMTk`` as four rates, cache rates derived when not pinned."""
    return _complete({rate: float(value) for rate, value in price_mtk.items() if rate in RATES})


# ── resolving the members' prices ─────────────────────────────────────────────


def resolve_prices(members: list[tuple[str, Any]], *, fetch: bool) -> PriceBook:
    """The price book for ``members`` (``(role, RoleModelConfig)`` pairs), one entry per
    (provider, model); ``fetch`` as in :func:`load_sources`."""
    loaded, warnings = load_sources(fetch=fetch)
    return price_book(members, loaded, warnings)


def price_book(members: list[tuple[str, Any]], loaded: dict[str, tuple[dict[str, Any], SourceCopy]],
               warnings: list[str]) -> PriceBook:
    """Resolve each (provider, model) of ``members`` against the ``loaded`` sources."""
    book = PriceBook(sources={name: copy for name, (_, copy) in loaded.items()}, warnings=list(warnings))
    grouped: dict[tuple[str, str], list[tuple[str, Any]]] = {}
    for role, member in members:
        grouped.setdefault((member.provider, member.model), []).append((role, member))
    for (provider, model), named in grouped.items():
        found = {name: rates for name, (data, _) in loaded.items()
                 if (rates := source_rates(name, data, provider, model)) is not None}
        labels = [f"{role}/{member.name}" for role, member in named]
        if not found:
            rates = config_rates(named[0][1].priceMTk)
            book.warnings.append(
                f"{provider}/{model} ({', '.join(labels)}): no source prices it; booked at config priceMTk "
                + ("input {input:g}, output {output:g} per MTok".format(**rates) if named[0][1].priceMTk
                   else "(none set: $0)"))
            book.prices.append(ModelPrice(provider=provider, model=model, members=labels, source="config", **rates))
            continue
        names = list(found)
        if provider in PEAK_PRICED:
            rates = _complete({rate: max(found[name][rate] for name in names if rate in found[name])
                               for rate in RATES if any(rate in found[name] for name in names)})
            source = "+".join(names)
            book.notes.append(f"{provider} prices by time of day ({PEAK_PRICED[provider]}): {model} is booked at "
                              f"the highest rate of {', '.join(names)}, and its sources are not cross-checked")
            if len(names) < len(SOURCES):
                book.warnings.append(f"{provider}/{model}: priced by time of day and only {names[0]} prices it, so "
                                     "it is booked at that source's rate, which may be below the peak")
        else:
            rates, source = _complete(found[names[0]]), names[0]
            if len(names) > 1:
                book.warnings += _disagreements(provider, model, names[0], found[names[0]], names[1], found[names[1]])
        fetched = book.sources[names[0]].fetched_at
        book.prices.append(ModelPrice(provider=provider, model=model, members=labels, source=source,
                                      fetched_at=fetched, **rates))
    return book


def _disagreements(provider: str, model: str, first: str, a: dict[str, float], second: str,
                   b: dict[str, float]) -> list[str]:
    """A warning per rate both sources state that differs by more than :data:`DISAGREEMENT` of the booked one."""
    return [f"{provider}/{model}: {rate} is {a[rate]:g} per MTok on {first} (booked) and {b[rate]:g} on {second}"
            for rate in RATES if rate in a and rate in b and abs(a[rate] - b[rate]) > DISAGREEMENT * a[rate]]


def configured_members() -> list[tuple[str, Any]]:
    """Every member ``models.yaml`` configures, as ``(role, RoleModelConfig)``."""
    from auto_research.models.registry import load_registry

    return [(role, member) for role, group in sorted(load_registry().config.roles.items())
            for member in group.members]


@lru_cache(maxsize=4)
def _cached_sources(key: tuple) -> tuple[dict[str, tuple[dict[str, Any], SourceCopy]], tuple[str, ...]]:
    del key  # the data dir and its copies' meta times: the copies are read again once one changes
    loaded, warnings = load_sources(fetch=False)
    return loaded, tuple(warnings)


def _stamp(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def unbound_price(member: Any) -> ModelPrice:
    """A member's price outside a run's book: the cached copies (never a fetch), then ``priceMTk``."""
    key = (str(cache_dir()), *(_stamp(_paths(name)[1]) for name, _ in SOURCES))
    loaded, warnings = _cached_sources(key)
    return price_book([("", member)], loaded, list(warnings)).prices[0]


# ── the launch check ──────────────────────────────────────────────────────────


async def check_model_prices() -> None:
    """Launch preflight: fetch the sources, resolve every configured member's rates, record them on
    the ledger and bind them to the run's meter. A resume's meter already holds what its launch
    recorded, so nothing is fetched. Fetch failures, members priced from config and sources that
    disagree are warnings, never a refusal."""
    from auto_research.observability.costs import current_cost_meter
    from auto_research.preflight import PreflightWarning

    meter = current_cost_meter()
    if meter is not None and meter.prices is not None:
        return
    # In a thread: the fetches never hold the run's event loop (a /stop still lands).
    book = await asyncio.to_thread(resolve_prices, configured_members(), fetch=True)
    if meter is not None:
        await meter.bind_prices(book)
    if book.warnings:
        raise PreflightWarning("; ".join(book.warnings))


__all__ = [
    "DISAGREEMENT", "MODELS_DEV_PROVIDER", "ModelPrice", "PEAK_PRICED", "PRICES_EVENT", "PriceBook", "SOURCES",
    "SourceCopy", "cache_dir", "check_model_prices", "config_rates", "configured_members", "litellm_candidates",
    "load_sources", "price_book", "resolve_prices", "source_rates", "unbound_price",
]

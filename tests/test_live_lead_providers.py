"""Opt-in LIVE probe: can every vendor hold the **coordinating analyst** seat (the lead's, step 6a)?

    pytest tests/test_live_lead_providers.py --live -s

**What this is now.** It began as a single-call check that each vendor could fill `author_chain`'s
nested argument. The 2026-09-12 refactor replaced the lead's five decision forms with **one loop
that ends on `turn_end`, whose report IS its decision**, so the question worth asking per vendor
grew with it: not "can it fill this one schema" but "can it hold the seat for a realistic turn".
Three cells, in increasing realism — the schema, the full cycle, and the replay.

**Tool search does not apply to this role, and that is by construction rather than an omission.**
`ReadOnlyToolProvider` sets `defer_loading` on nothing, so a lead's tools are all resident and the
provider-side search step never runs. (Measured the hard way: the injection-race probe was written
against the lead first and recorded six turns with no server-tool block at all.) The role that
defers is the worker, and its probe is `tests/test_live_injection_race.py`.

**Why this exists.** The whole lead-as-forms refactor turns on one tool. `author_chain`'s argument
nested objects (until 2026-11-30 `first_link: ToolSpec` plus `additional_links: [ToolSpec, …]`, now `links: [ToolSpec, …]`), and the array half
is `items: {$ref}` in JSON Schema —
measured 2026-08-24 as the exact position **Qwen refuses** (0/5 draws) while DeepSeek is the mirror
case, each needing opposite treatment. That measurement was taken on **output** schemas, and a
tool's `input_schema` travels a different path through each adapter, so it did not settle this.

It was settled by probing before the forms were written (a one-off probe of every vendor, for
cents, the way `tool_choice="none"` was established before that change was made): all five vendors
accept the nested object array and fill it. This is that probe promoted into the suite, so the
measurement is re-runnable rather than a note in a changelog — and upgraded, because it sends the
**real** `author_chain_tool_def()` rather than a miniature of it, and validates what comes back
through the **real** handler into a real `ToolSpec`.

Routed through `ModelHandle`, never `provider.call`: the 2026-08-06 lesson is that a live test
below the handle skips the layer the defects live in (the schema shims, the media guard, key
rotation).

**Assertions stay on our side of the boundary**: that the vendor accepted the tool, filed at least
one link, and that every link validates into `ToolSpec` — the object the harness then acts on.
Which `disposition` a model chose is *quality* and is recorded, never asserted; the responses land
under `logs/dev/form-shapes/` for hand reading.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from dotenv import load_dotenv

from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

load_dotenv()

# The lead axis of the science sweep, plus the two vendors that back the co-lead and the coder —
# every seat that could ever be handed this tool. Model ids are named here the way
# `tests/test_live_schema_matrix.py` names them: a live test states the vendor build it measured,
# while the runtime still resolves its own models from config.
# No per-call output cap on the Responses-dialect vendors, which is what production sends after
# the 2026-09-02 ruling — and this test is where the reason was measured. At 8,000,
# `deepseek-v4-pro` at `high` effort returned an empty 200 on the real form:
# `output_tokens: 8000, reasoning_tokens: 8000`, `parts: ['reasoning']`. It had spent the entire
# allowance reasoning about a large tool schema and emitted nothing — billed in full, delivering
# nothing, which is strictly worse than no cap at all. Anthropic keeps a number because its
# Messages API requires one and the adapter falls back to 1024 without it.
#
# It is also why every record below carries `usage`: the first one recorded only `text: ""`, which
# reads as "the model said nothing" and hides the actual cause.
MEMBERS = [
    ("anthropic", "claude-opus-5", {"thinking": {"type": "adaptive"}, "max_tokens": 21000}),
    ("openai", "gpt-5.6-sol", {"reasoning": {"effort": "high"}}),
    ("dashscope", "qwen3.8-max", {"reasoning": {"effort": "high"}}),
    ("zai", "glm-5.3", {"reasoning": {"effort": "high"}}),
    ("deepseek", "deepseek-v4-pro", {"reasoning": {"effort": "high"}}),
    # Wired and holding a graph role, so it is measured here even though [I8] records its
    # multi-turn tool use as broken: a cell that reports a limitation is a result, and being
    # absent from the matrix is not. Its thinking control is per-vendor, hence the different key.
    ("google", "gemini-3.5-flash", {"thinking_config": {"thinking_level": "high"}}),
]

# Domain-neutral in its shape and specific in its content: one capability that exists in `lib/`
# unexposed and one that is absent, which is the pair that makes `disposition` a real choice
# rather than a coin flip. It names no test scenario the sweep measures.
PROMPT = (
    "An analyst reports the toolkit cannot produce energy-resolved IXPE polarization cubes for "
    "more than one observation at a time, and cannot fit a linear model to PD versus energy. "
    "The reduction code already exists in xspec_utils/lib/red_ixpe.py but is not exposed as a "
    "tool; the curve fit does not exist anywhere.\n\n"
    "File the chain of tool briefs needed, using author_chain. Two links at minimum."
)


def _handle(provider_name: str, model: str, parameters: dict):
    from auto_research.models.providers import provider_for
    from auto_research.models.types import ModelHandle, RoleModelConfig

    config = RoleModelConfig(
        name=f"lead_probe_{provider_name}",
        provider=provider_name,
        model=model,
        parameters=parameters,
    )
    return ModelHandle(role="analyst_lead", config=config, provider=provider_for(provider_name))


@pytest.mark.parametrize(
    "provider_name,model,parameters", MEMBERS, ids=[f"{p}:{m}" for p, m, _ in MEMBERS]
)
def test_live_vendor_fills_the_nested_author_chain_brief(provider_name, model, parameters):
    """Cell 1 — the schema. `author_chain` nests an object array, the position Qwen was measured
    refusing on OUTPUT schemas, and it survives as the lead's only form."""
    from auto_research.agents.react import (
        AUTHOR_CHAIN_TOOL,
        author_chain_tool_def,
        execute_author_chain,
    )
    from auto_research.models.types import ModelMessage

    definition = author_chain_tool_def()
    handle = _handle(provider_name, model, parameters)

    async def run():
        response = await handle.call(
            [ModelMessage(role="user", content=PROMPT)],
            tools=[definition],
            tool_choice="auto",
        )
        calls = [c for c in (response.tool_calls or ()) if c.name == AUTHOR_CHAIN_TOOL]
        if not calls:
            return response, None, None
        # The real handler, so what is asserted is that the arguments survive the path the
        # runtime actually puts them through — not that the JSON merely parsed.
        from auto_research.units.pipeline import Chain

        cycle = Chain(lead=None)  # the holder's chain, filing only (row K4)
        outcome = await execute_author_chain(cycle, dict(calls[0].arguments or {}))
        return response, cycle, outcome

    response, cycle, outcome = asyncio.run(run())

    # `usage` and the part count are load-bearing, not decoration: a vendor that returns an empty
    # 200 could have refused the shape or spent its whole output budget reasoning, and those call
    # for opposite fixes. Without them this record reads as "said nothing", which is the
    # results-reader failure that has cost this project paid runs before — a reader pointed at the
    # wrong field looks exactly like a boring finding.
    usage = getattr(response, "usage", None)
    record = {
        "provider": provider_name,
        "model": model,
        "brief": bool(cycle.brief) if cycle is not None else None,
        "handler_error": outcome.is_error if outcome is not None else None,
        "handler_text": outcome.text if outcome is not None else None,
        "usage": usage.model_dump(mode="json") if usage is not None else None,
        "provider_part_types": sorted(
            {str(part.get("type", "?")) for part in (response.provider_parts or []) if isinstance(part, dict)}
        ),
        "n_tool_calls": len(response.tool_calls or ()),
        "text": (response.content or "")[:600],
        "specs": (
            [spec.model_dump(mode="json") for spec in cycle.brief.tool_specs]
            if cycle is not None and cycle.brief is not None
            else []
        ),
    }
    path = dev_log_path("lead-providers", f"schema_{provider_name}_{model}".replace("/", "_"), ".json")
    path.write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")

    specs = record["specs"]
    print(
        f"\n[schema {provider_name}:{model}] brief={record['brief']} links={len(specs)} "
        f"dispositions={[s.get('disposition') for s in specs]} → {path}"
    )

    assert cycle is not None, (
        f"{provider_name}:{model} accepted the tool but filed nothing "
        f"(usage={record['usage']}, parts={record['provider_part_types']}); "
        f"it answered: {record['text'][:200]!r}"
    )
    assert outcome is not None and not outcome.is_error, (
        f"the real handler rejected {provider_name}:{model}'s arguments: {record['handler_text']}"
    )
    assert cycle.brief is not None and cycle.brief.tool_specs, (
        "an empty chain came through: the handler refuses an empty `links`, so this means the "
        "refusal was bypassed"
    )
    for spec in cycle.brief.tool_specs:
        # Validated into the real model by the handler; these are the lead-owned fields that
        # appeared in no channel before the forms existed.
        assert spec.target_domain and spec.disposition and spec.validation_data


# ── cell 2: the whole cycle, per vendor — the assertion of the rewritten lead ─


def _brief(run_id: str, record: dict) -> str:
    """The reviewer's brief to its coordinator: two analysts' disagreeing measurements, each minted in the
    run's one receipt store as a toolkit result its brief names by handle (view is global), and the first
    analyst's `tool_request` (CLAUDE.md §9.8), validated on ``record``. The receipts' producer
    (`xspec_utils.pcube_broadband`) is a stand-in: no such toolkit tool exists; the cell measures the
    coordinator holding its seat, not the measurement.

    This is the payload the coordinator actually gets, so a vendor that mishandles a large nested
    payload fails here rather than in production."""
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from auto_research.schemas import AnalystToolRequest
    from auto_research.toolkit_contract import toolkit
    from tests import live_team

    store = ReceiptStore.for_run(run_dir(run_id))
    producer = f"{toolkit().name}.xspec_utils.pcube_broadband"
    w0 = store.mint(source="analyst_worker_0", kind="result", produced_by=producer,
                    data="broadband (2-8 keV) PD = 4.0 +/- 0.2 %; PA = -20.4 +/- 1.7 deg")
    w1 = store.mint(source="analyst_worker_1", kind="result", produced_by=producer,
                    data="broadband (2-8 keV) PD = 3.4 +/- 0.2 %; PA = -21.0 +/- 1.8 deg")
    request = AnalystToolRequest(
        science_context=(
            "Energy-resolved polarization cubes are needed for more than one observation at a "
            "time; the reduction exists in xspec_utils/lib/red_ixpe.py but is not exposed."
        ),
        expected_behavior=(
            "ixpe_pcube_bands(ixpe, bands) -> per-band PD/PA with 1-sigma errors, where ixpe is "
            "the list of the observations' raw-product records as the data catalog lists them."
        ),
        proposed_tool_name="ixpe_pcube_bands",
        validation_data=[record],
        arguments=[{"name": "ixpe", "kind": "record", "description": "the observations' raw-product records"},
                   {"name": "bands", "kind": "parameter", "type": "list[list[float]]", "description": "keV bands"}],
        returns=[{"key": k, "type": "list[float]", "role": "measured"} for k in ("pd", "pd_err", "pa", "pa_err")],
    )
    return live_team.request_brief(request, ask=(
        "Settle the per-band IXPE polarization question for Cyg X-1. Two analysts disagree on the broadband "
        f"value: one measured it in {w0.handle}, the other in {w1.handle} (view_receipt opens each), and the "
        "first could not do the per-band split. Settle the toolkit question with author_chain where a tool "
        "is missing, then file your report and call turn_end."))


def _analyst_with(probe) -> tuple[list, str]:
    """The ``analyst`` role's configured members with ``probe`` added (main's ruling, row 6a LV2 #11): the
    cell pins only the coordinator seat to it, so the analysts it spawns stay on the role's first
    member, as configured. Returns (the role's members, the probe's member name); a probe the role
    already holds is that member, nothing added."""
    import yaml

    from auto_research.config_paths import models_yaml
    from tests.seats import configured_seat

    count = len(yaml.safe_load(models_yaml().read_text(encoding="utf-8"))["roles"]["analyst"]["members"])
    members = [configured_seat("analyst", i) for i in range(count)]
    same = [m for m in members if (m.provider, m.model) == (probe.provider, probe.model)]
    if not same:
        members.append(probe)
    return members, (same[0] if same else probe).member()["name"]


def _decorrelated(provider_name: str) -> dict:
    """Seat overrides that let ``provider_name`` hold the coding pipeline's grant under production's
    vendor rules (row K6: coder ≠ holder, co-lead ≠ holder, coder ≠ co-lead, checked at launch): the
    configured coder and co-lead, each replaced by an Anthropic member when it shares the holder's
    vendor (the coding sessions are stubbed, so the coder only has to be a legal seat)."""
    from auto_research.models import resolve
    from auto_research.sandbox.coder.harness import coder_member
    from tests.seats import seat

    out: dict = {}
    if coder_member().provider == provider_name:
        out["coder"] = seat("anthropic", "claude-sonnet-5", harness="claude-agent-sdk")
    if resolve("analyst_colead").handles[0].config.provider == provider_name:
        out["analyst_colead"] = seat("anthropic", "claude-opus-5")
    return out


@pytest.mark.parametrize(
    "provider_name,model,parameters", MEMBERS, ids=[f"{p}:{m}" for p, m, _ in MEMBERS]
)
def test_live_vendor_holds_the_lead_seat_through_a_full_cycle(
    provider_name, model, parameters, tmp_path, monkeypatch
):
    """Cell 2 — the coordinating analyst (step 6a: the lead's seat), per vendor, on the production path.

    One real coordinator turn on production's run path (``tests/live_team.py``: the launch with the real
    store, ``wire_seats`` on the configured reviewer and coordinator, the run's teardown) over a fresh
    clone of the configured toolkit (``live_team.toolkit_run``), the vendor's member added to the
    ``analyst`` role and only the coordinator seat pinned to it (its children stay on the role's first
    member; main's ruling), its turn the reviewer's brief
    (``live_team.child_turn``) carrying two disagreeing measurements and a tool request: the real
    read-only tool loop, a briefed chain whose coding sessions are stubbed, and a turn that must end on
    a **validated** `turn_end`. This is the cell that asserts the coordinator seat holds on a vendor
    other than the one it was developed against.

    Assertions stay on our side: a report is filed, it meets the report's own rules (a summary; findings
    when it succeeded), and the declared
    tool set never shrank mid-conversation. Decision *quality* is recorded for hand reading, never
    asserted.
    """
    from auto_research.models.types import ModelHandle
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import CURRENT_INSTANCE
    from tests import live_team
    from tests.chain_stub import stub_chain_driver
    from tests.live_store import product_record
    from tests.seats import seat

    driven = stub_chain_driver(monkeypatch)
    analyst, member = _analyst_with(seat(provider_name, model, parameters=parameters))
    seats = {"analyst": analyst, **_decorrelated(provider_name)}
    name = f"{provider_name}-{model}".replace("/", "-").replace(":", "-")
    run, _toolkit = live_team.toolkit_run(monkeypatch, f"lead_providers_{name}", seats=seats, tool_author_cap=2,
                                          folder=dev_log_path("lead-providers", f"cycle_{name}", "").parent)
    run.ledger = dev_log_path("lead-providers", f"cycle_{name}_monitor", ".jsonl")
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    declared: list[frozenset] = []
    real_call = ModelHandle.call

    async def recorded(self, messages, **kwargs):
        # The coordinator's requests only (its children's run on their own members), each one's
        # declared tool names, then the real call.
        if CURRENT_INSTANCE.get() == live_team.COORDINATOR:
            declared.append(frozenset(t["name"] for t in (kwargs.get("tools") or [])))
        return await real_call(self, messages, **kwargs)

    monkeypatch.setattr(ModelHandle, "call", recorded)

    async def step(team):
        lead = team.unit(live_team.COORDINATOR)
        assert lead.model.config.model == model, f"the coordinator runs {lead.model.config.model}, not {model}"
        return await live_team.child_turn(team, "reviewer", live_team.COORDINATOR,
                                          _brief(run.run_id, await product_record("ixpe", "01002901", "raw")))

    report, raised = None, None
    try:
        coordinator = live_team.configured_seat(run, live_team.COORDINATOR, edits={"model": f"analyst/{member}"})
        report = live_team.drive(run, monitor, live_team.coordinator_team(run, name="lead_providers",
                                                                          coordinator=coordinator), step)
    except Exception as exc:  # noqa: BLE001 — recorded, then asserted below
        raised = exc
    record = {
        "provider": provider_name,
        "model": model,
        "raised": repr(raised) if raised else None,
        "requests": len(declared),
        "links_driven": [s.proposed_tool_name for s in driven],
        "report": report.model_dump(mode="json") if report is not None else None,
        "cost_usd": live_team.cost_usd(monitor),
    }
    path = dev_log_path("lead-providers", f"cycle_{provider_name}_{model}".replace("/", "_"), ".json")
    path.write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")
    print(
        f"\n[cycle {provider_name}:{model}] filed={report is not None} turns={len(declared)} "
        f"links={len(driven)} status={getattr(report, 'status', None)} → {path}"
    )

    # The declared set is monotonic: a set that shrinks mid-conversation lets a replayed
    # trajectory name a tool the request no longer declares (the 2026-07-29 run-killer).
    for earlier, later in zip(declared, declared[1:]):
        assert not (earlier - later), f"the declared tool set lost {sorted(earlier - later)}"

    # `child_turn` returns only a report filed through an accepted `turn_end`; a turn that ran out of
    # budget, fell silent or failed raises (nothing is composed on its behalf).
    assert raised is None and report is not None, (
        f"{provider_name}:{model} held the seat but filed no report — the report IS the decision, "
        f"and nothing is composed on its behalf: {raised!r}"
    )
    # `turn_end` accepted it, so the report's own requirements must hold — this re-checks them from
    # outside the validator, which is the only way to catch a validator that passed wrongly.
    # (`analyst_rules`: a summary always, findings when the report says it succeeded).
    assert report.summary, "turn_end accepted a report with no summary"
    if report.status == "succeeded":
        assert report.findings, "turn_end accepted a succeeded report with no findings"


# ── cell 3: replay — the run-killer class, per vendor ────────────────────────


@pytest.mark.parametrize(
    "provider_name,model,parameters", MEMBERS, ids=[f"{p}:{m}" for p, m, _ in MEMBERS]
)
def test_live_vendor_accepts_its_own_replayed_trajectory(
    provider_name, model, parameters, tmp_path
):
    """Cell 3 — hand the vendor back its own history and ask for one more turn.

    Three run-killers in one week (2026-08-03 to 08-06) were all the same mistake: a trajectory
    replayed in a shape the provider would not take back. The history is **real, not invented** —
    a first turn is driven live, and its own messages are the payload for the second — because a
    hand-built `provider_parts` array would test my idea of the vendor's shape rather than the
    vendor's.
    """
    from auto_research.models.types import ModelMessage
    from auto_research.agents.react import ReadOnlyToolProvider

    handle = _handle(provider_name, model, parameters)
    tools = ReadOnlyToolProvider(roots=[tmp_path], include_text_search=False)
    definitions = tools.tool_definitions()
    (tmp_path / "notes.txt").write_text("PD = 4.0 +/- 0.2 %\n", encoding="utf-8")

    async def run():
        first = [
            ModelMessage(role="user", content=(
                f"Read {tmp_path / 'notes.txt'} with your tools and tell me the value it holds."
            )),
        ]
        turn1 = await handle.call(first, tools=definitions, tool_choice="auto")
        if not turn1.tool_calls:
            return turn1, None, None
        # Execute for real, then hand the WHOLE turn back — this is what `_react` does.
        from auto_research.models.types import ToolResultMessage, ToolResultPart

        parts = []
        for call in turn1.tool_calls:
            outcome = await tools.execute(call.name, dict(call.arguments or {}))
            parts.append(
                ToolResultPart(tool_call_id=call.id, name=call.name, content=outcome.text[:2000])
            )
        replayed = [*first, turn1, ToolResultMessage(results=parts)]
        turn2 = await handle.call(replayed, tools=definitions, tool_choice="auto")
        return turn1, turn2, replayed

    turn1, turn2, replayed = asyncio.run(run())

    record = {
        "provider": provider_name,
        "model": model,
        "turn1_parts": sorted({str(p.get("type", "?")) for p in (turn1.provider_parts or [])}),
        "turn1_tool_calls": [c.name for c in (turn1.tool_calls or ())],
        "replayed_turns": len(replayed) if replayed else 0,
        "turn2_text": (turn2.content or "")[:600] if turn2 is not None else None,
        "turn2_stop": getattr(turn2, "stop", None) if turn2 is not None else None,
    }
    path = dev_log_path("lead-providers", f"replay_{provider_name}_{model}".replace("/", "_"), ".json")
    path.write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"\n[replay {provider_name}:{model}] parts={record['turn1_parts']} "
          f"replayed={record['replayed_turns']} → {path}")

    if turn2 is None:
        pytest.skip(
            f"{provider_name}:{model} called no tool on the first turn, so there was no trajectory "
            "to replay — see the recorded turn for what it did instead"
        )
    # The vendor took its own history back. That is the whole assertion: the failures this guards
    # were 400s at the transport, not bad answers.
    assert turn2.stop not in ("transient", "refusal"), (
        f"{provider_name}:{model} rejected its own replayed trajectory (stop={turn2.stop})"
    )

"""Opt-in LIVE probe: can every vendor hold the **coordinating analyst** seat (the lead's, step 6a)?

    pytest tests/test_live_lead_providers.py --live -s

**What this is now** (rulings 2026-12-01, F4). It began as a single-call check that each vendor could
fill `author_chain`'s nested argument; a one-shot call never shows the model the refusal it would correct
in a real turn (GLM's `"null"`, 2026-12-01). Three cells:

* cell 1, per vendor: one real coordinator turn on production's wiring and loop
  (``tests/live_team.py``), the coder's SDK client faked (``tests.doubles.fake_coder``: it edits
  nothing, so production's session, submit and link close run, at no coder or gate cost); the verdict
  is whether the turn filed a valid chain, plus the report rules and a monotonic tool set;
* cell 2, the configured coordinator only: the same turn with the real coder, CI pipeline and co-lead,
  so the grid proves one real authoring cycle end to end;
* cell 3, per vendor: the vendor takes back its own replayed trajectory.

**Tool search does not apply to this role, and that is by construction rather than an omission.**
`ReadOnlyToolProvider` sets `defer_loading` on nothing, so a lead's tools are all resident and the
provider-side search step never runs. (Measured the hard way: the injection-race probe was written
against the lead first and recorded six turns with no server-tool block at all.) The role that
defers is the worker, and its probe is `tests/test_live_injection_race.py`.

**Why this exists.** The whole lead-as-forms refactor turns on one tool. `author_chain`'s argument
nests objects (`links: [ToolSpec, …]`), and the array half is `items: {$ref}` in JSON Schema, measured
2026-08-24 as the exact position Qwen refuses on output schemas. Cell 1 sends the **real** tool through
the **real** loop and handler, so a refusal reaches the model as it would in a run.

**Assertions stay on our side of the boundary**: that the turn filed an accepted chain whose links carry
the lead-owned fields, a report that meets its own rules, and a tool set that never shrank. Which
`disposition` a model chose is *quality*, recorded under `logs/dev/lead-providers/`, never asserted.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

# The lead axis of the science sweep, plus the two vendors that back the co-lead and the coder —
# every seat that could ever be handed this tool. Model ids are named here the way
# `tests/test_live_schema_matrix.py` names them: a live test states the vendor build it measured,
# while the runtime still resolves its own models from config.
# No per-call output cap on the Responses-dialect vendors, which is what production sends after
# the 2026-09-02 ruling — and this test is where the reason was measured. At 8,000,
# `deepseek-v4-pro` (no longer configured) at `high` effort returned an empty 200 on the real form:
# `output_tokens: 8000, reasoning_tokens: 8000`, `parts: ['reasoning']`. It had spent the entire
# allowance reasoning about a large tool schema and emitted nothing — billed in full, delivering
# nothing, which is strictly worse than no cap at all. Anthropic keeps a number because its
# Messages API requires one and the adapter falls back to 1024 without it.
#
# It is also why every record below carries `usage`: the first one recorded only `text: ""`, which
# reads as "the model said nothing" and hides the actual cause.
MEMBERS = [
    ("anthropic", "claude-opus-5", {"thinking": {"type": "adaptive"}}),
    ("openai", "gpt-5.6-sol", {"reasoning": {"effort": "high"}}),
    ("dashscope", "qwen4-max", {"reasoning": {"effort": "high"}}),
    ("zai", "glm-5.3", {"reasoning": {"effort": "high"}}),
    ("deepseek", "deepseek-flash", {"reasoning": {"effort": "high"}}),  # V4.1-Flash: DeepSeek's default (user, 2026-12-02)
    # Google: dropped from the live grid 2026-12-01 (its adapter is stale against Google's current API).
]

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


def _brief(run_id: str, record: dict) -> str:
    """The reviewer's brief to its coordinator: two analysts' disagreeing measurements, each minted in the
    run's one receipt store as a toolkit result its brief names by handle (view is global), and the first
    analyst's `tool_request` (CLAUDE.md §9.8), its `validation_data` left empty: the brief names the
    observation by identifier only, so the team reaches ``record`` through the toolkit's `data_catalog`
    (module unit_repl: no `catalog_query`; the premise holds by construction: no record in the brief or
    the stand-in receipts). The receipts' producer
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
        arguments=[{"name": "ixpe", "kind": "record", "description": "the observations' raw-product records"},
                   {"name": "bands", "kind": "parameter", "type": "list[list[float]]", "description": "keV bands"}],
        returns=[{"key": k, "type": "list[float]", "role": "measured"} for k in ("pd", "pd_err", "pa", "pa_err")],
    )
    return live_team.request_brief(request, ask=(
        "Settle the per-band IXPE polarization question for Cyg X-1 (IXPE observation 01002901). Two analysts disagree on the broadband "
        f"value: one measured it in {w0.handle}, the other in {w1.handle} (view_receipt opens each), and the "
        "first could not do the per-band split. Settle the toolkit question with author_chain where a tool "
        "is missing, then file your report and call turn_end. Work with the data the store already holds and "
        "the receipts named here; leave any new download for a later run."))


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
    vendor (cell 1 fakes the coder's SDK client, so its coder only has to be a legal seat)."""
    from auto_research.models import resolve
    from auto_research.sandbox.coder.harness import coder_member
    from tests.seats import seat

    out: dict = {}
    if coder_member().provider == provider_name:
        out["coder"] = seat("anthropic", "claude-sonnet-5", harness="claude-agent-sdk")
    if resolve("analyst_colead").handles[0].config.provider == provider_name:
        out["analyst_colead"] = seat("anthropic", "claude-opus-5")
    return out


def _coordinator_turn(cell: str, monkeypatch, *, probe=None, fake: bool) -> dict:
    """One coordinator turn on production's run path (``tests/live_team.py``: the launch with the real store,
    ``wire_seats`` on the configured reviewer and coordinator, the run's teardown) over a fresh clone of the
    configured toolkit, its turn the reviewer's brief (:func:`_brief`) carrying two disagreeing
    measurements and a tool request. ``probe``: a vendor's member added to the ``analyst`` role with only
    the coordinator pinned to it (its children stay on the role's first member; main's ruling), else the
    configured coordinator. ``fake``: the coder's SDK client faked (``tests.doubles.fake_coder``) and
    ``tool_author_submit_cap: 0``, so production's "submissions are used" path closes each link; else
    the real coder, CI pipeline and co-lead. Returns the cell's record (``tests.record.Record``)."""
    from auto_research.models.types import ModelHandle
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import CURRENT_INSTANCE
    from tests import live_team
    from tests.doubles import fake_coder
    from tests.live_store import product_record
    from tests.record import Record

    seats, member = {}, None
    if probe is not None:
        analyst, member = _analyst_with(probe)
        seats = {"analyst": analyst, **_decorrelated(probe.provider)}
    # The real cycle proves one link end to end: one credit, so a queued second link closes unopened
    # (2026-12-03: link 1 took 78 min and spec2 waited behind it).
    overrides = {"tool_author_cap": 2 if fake else 1, **({"tool_author_submit_cap": 0} if fake else {})}
    run, _toolkit = live_team.toolkit_run(monkeypatch, f"lead_providers_{cell}", seats=seats,
                                          folder=dev_log_path("lead-providers", cell, "").parent, **overrides)
    run.ledger = dev_log_path("lead-providers", f"{cell}_monitor", ".jsonl")
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    coder = fake_coder(monkeypatch) if fake else None
    declared: list[frozenset] = []
    real_call = ModelHandle.call

    async def recorded(self, messages, **kwargs):
        # The coordinator's requests only (its children's run on their own members), each one's
        # declared tool names, then the real call.
        # The co-lead's review calls run in the holder's instance context; its role tells them apart.
        if CURRENT_INSTANCE.get() == live_team.COORDINATOR and self.role != "analyst_colead":
            declared.append(frozenset(t["name"] for t in (kwargs.get("tools") or [])))
        return await real_call(self, messages, **kwargs)

    monkeypatch.setattr(ModelHandle, "call", recorded)

    stored: dict = {}

    async def step(team):
        stored.update(await product_record("ixpe", "01002901", "raw"))
        lead = team.unit(live_team.COORDINATOR)
        if probe is not None:
            assert lead.model.config.model == probe.model, f"the coordinator runs {lead.model.config.model}"
        return await live_team.child_turn(team, "reviewer", live_team.COORDINATOR,
                                          _brief(run.run_id, stored),
                                          timeout=turn_s)

    # A real authoring cycle (planning, coder, CI, co-lead) ran 46 min in the chain-planning cell
    # (2026-12-02); here three submissions took 86 min and the 90-min limit fired as the link closed
    # (2026-12-03); the faked coder's turns end in minutes.
    turn_s = 1800 if fake else 9000
    record = Record(cell=cell, fake_coder=fake)
    report, raised = None, None
    try:
        edits = {"model": f"analyst/{member}"} if member else {}
        coordinator = live_team.configured_seat(run, live_team.COORDINATOR, edits=edits) if edits else None
        report = live_team.drive(run, monitor, live_team.coordinator_team(run, name="lead_providers",
                                                                          coordinator=coordinator), step,
                                 timeout=turn_s + 600)
    except Exception as exc:  # noqa: BLE001 — recorded, then asserted by the cell
        raised = exc
    rows = live_team.rows_of(run.ledger)
    chain = live_team.chain_of(rows, live_team.COORDINATOR)
    refused = [r.get("text") for r in live_team.tool_results(rows, live_team.COORDINATOR, "author_chain")
               if r.get("is_error")]
    events = [r.get("event") for r in rows]
    record.update(
        coder_turns_ended=events.count("coder.turn_end"), start_failed=events.count("coder.start_failed"),
        gate_results=[(r.get("data") or {}).get("passed") for r in rows if r.get("event") == "gate.result"],
        reviews=events.count("review.result"),
        catalog_calls=sum(1 for r in rows if r.get("event", "").endswith(".tool_result")
                          and "data_catalog" in str((r.get("data") or {}).get("tool"))),
        record_key=stored.get("key"),
        raised=repr(raised) if raised else None, requests=len(declared), declared=declared,
        links=[link for filed in chain["filed"] for link in filed.get("links") or []],
        refused_chains=refused, opened=chain["opened"],
        coder_turns=len(coder.sent) if coder is not None else None,
        report=report, cost_usd=live_team.cost_usd(monitor))
    path = dev_log_path("lead-providers", cell, ".json")
    path.write_text(json.dumps({k: v for k, v in record.items() if k not in ("declared", "report")}
                               | {"report": report.model_dump(mode="json") if report is not None else None},
                               indent=2, default=str) + "\n", encoding="utf-8")
    print(f"\n[{cell}] filed={report is not None} requests={len(declared)} links={len(record['links'])} "
          f"refused_chains={len(refused)} status={getattr(report, 'status', None)} → {path}")
    return record


def _assert_the_seat_held(record: dict) -> None:
    """What a coordinator turn must show whatever model holds the seat: a monotonic tool set, a report
    filed through an accepted ``turn_end`` that meets its own rules, and an accepted chain whose every
    link carries the lead-owned fields (the handler validated it into a ``ToolSpec``)."""
    declared = record["declared"]
    assert record["requests"] >= 1, "no request of the coordinator was recorded: nothing below would be measured"
    # A set that shrinks mid-conversation lets a replayed trajectory name a tool the request no longer
    # declares (the 2026-07-29 run-killer).
    for earlier, later in zip(declared, declared[1:]):
        assert not (earlier - later), f"the declared tool set lost {sorted(earlier - later)}"
    report = record["report"]
    # `child_turn` returns only a report filed through an accepted `turn_end`; a turn that ran out of
    # budget, fell silent or failed raises (nothing is composed on its behalf).
    assert record["raised"] is None and report is not None, (
        f"the coordinator filed no report (the report IS the decision): {record['raised']}")
    # Re-checked from outside the validator, the only way to catch one that passed wrongly.
    assert report.summary, "turn_end accepted a report with no summary"
    if report.status == "succeeded":
        assert report.findings, "turn_end accepted a succeeded report with no findings"
    assert record["links"], (f"no author_chain was accepted ({len(record['refused_chains'])} refused: "
                             f"{record['refused_chains'][-1:]})")
    for link in record["links"]:
        assert link.get("target_domain") and link.get("disposition") and link.get("validation_data"), link
    # Module unit_repl: the brief names the observation, never its record, so the team found the record
    # through the toolkit's catalog (no `catalog_query` since row D1).
    assert record["catalog_calls"] >= 1, "no unit called data_catalog: the validation record came from elsewhere"
    assert any(record["record_key"] in json.dumps(link.get("validation_data")) for link in record["links"]), (
        "no filed link validates on the stored observation's record")


@pytest.mark.parametrize(
    "provider_name,model,parameters", MEMBERS, ids=[f"{p}:{m}" for p, m, _ in MEMBERS]
)
def test_live_vendor_files_a_valid_chain_in_a_real_coordinator_turn(provider_name, model, parameters,
                                                                     monkeypatch):
    """Cell 1, per vendor: one real coordinator turn (step 6a: the lead's seat) with the vendor's member
    pinned to the coordinator, the coder's SDK client faked, so every refusal the turn meets (a
    malformed `author_chain`, a refused `turn_end`) reaches the model as in a run. Verdict: the turn
    filed a valid chain and a report meeting its own rules."""
    from tests.seats import seat

    record = _coordinator_turn(f"chain_{provider_name}_{model}".replace("/", "_").replace(":", "_"),
                               monkeypatch, probe=seat(provider_name, model, parameters=parameters), fake=True)
    _assert_the_seat_held(record)
    # The fake took every coding turn (a coder it missed would run, and spend, for real).
    assert record["coder_turns"] >= record["opened"] >= 1, (record["coder_turns"], record["opened"])


def test_live_configured_coordinator_runs_a_real_authoring_cycle(monkeypatch):
    """Cell 2, the configured coordinator only (main's ruling, 2026-12-01): the same turn with the real
    coder, CI pipeline and decorrelated co-lead, so the grid proves one real authoring cycle end to end.
    Whether the co-lead approves is the model's judgement, recorded, never asserted; every link opened
    must close (the turn could not end otherwise)."""
    record = _coordinator_turn("cycle_configured", monkeypatch, fake=False)
    _assert_the_seat_held(record)
    assert record["opened"] >= 1, "the configured coordinator opened no coding link"
    # A real cycle ran: the coder started and took turns, the CI pipeline judged a submission, and a
    # passing one went to the co-lead (a start_failed link, or one closed unjudged, proves none of it).
    assert record["start_failed"] == 0 and record["coder_turns_ended"] >= 1, record
    assert record["gate_results"], "no submission reached the CI pipeline"
    if any(record["gate_results"]):
        assert record["reviews"] >= 1, "a submission passed the CI pipeline and no co-lead reviewed it"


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

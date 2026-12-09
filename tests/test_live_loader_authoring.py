"""Opt-in LIVE cells of the coordinator-driven tool-authoring path: the coordinator plans a chain,
and drives it.

Activate with:
    pytest tests/test_live_loader_authoring.py --live -q -s

Both cells run the configured team's coordinating analyst (step 6a: the lead's seat, holding the
coding pipeline's grant) on production's run path (``tests/live_team.py``: the launch with the real
store, ``wire_seats``, the run's teardown) over a fresh clone of the configured toolkit
(``live_team.toolkit_run``), its turn the reviewer's brief (``live_team.child_turn``: the reviewer's
``rebrief``, the reviewer held in its turn, never called) carrying a working analyst's tool request
(row 6a LV2; the lead's ``run_cycle`` over handed worker reports is gone with the debate):

* ``test_chain_planning_returns_ordered_chain`` — A8: given a multi-step prescription the toolkit
  lacks, the real coordinator plans an ordered chain of briefs up front; only the coder's SDK client is
  faked (``tests.doubles.fake_coder``, as the oracle fakes it), so production's own session, submit and
  link close run, and ``tool_author_submit_cap: 0`` closes each link at its first submit with no gate run.
* ``test_lead_cycle_authors_a_chain_end_to_end`` — one real coordinator turn whose chain production
  drives (coder → CI pipeline → decorrelated co-lead → commit through the merge queue). The brief's
  validation record is a real one read from the real store, which the CI pipeline copies into its
  throwaway store.

Observational (CLAUDE.md §10): ledger and record under ``logs/dev/P2/loader-test/``. The capability
texts live here in the test, never in a runtime prompt, so nothing leaks into the generic prompts.

The former ``test_loader_authoring_end_to_end`` (the lead authoring a joint multi-instrument loader
into an empty scaffold toolkit, Phase-2 step 7) was deleted 2026-11-11: the capability is
``xspec_utils.load_data``, its inputs are store records now, and the authoring path it drove is
measured by ``tests/test_live_red_coder_pressure.py`` and the chain cell here.
"""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from auto_research.schemas import HumanResponse
from auto_research.schemas.toolspec import AnalystToolRequest, ValidationDataset
from tests import live_team
from tests.seats import SeatOverride, from_seat, repo_config_dir, seat

pytestmark = pytest.mark.live

LOG_DIR = Path(__file__).resolve().parents[1] / "logs" / "dev" / "P2" / "loader-test"
#: The brief's validation input: the raw product of this IXPE observation in the real store.
VALIDATION = ("ixpe", "01002901", "raw")

# ── A8: chain-planning (the planning stage only — cheap, no coder/gate/science env) ──────────
# A multi-step prescription that genuinely needs several tools the toolkit lacks. The capability text
# lives here (never in a runtime prompt — no eval leak). This drives the real coordinator with its
# coder's SDK client faked, to validate it plans an ORDERED CHAIN of ≥2 tool briefs up front — the
# core A8 behavior — without the expensive coder / gate / co-lead path.
_CHAIN_SCIENCE_CONTEXT = (
    "A broadband polarization-vs-hardness survey of a black-hole X-ray binary cannot begin: the "
    "toolkit exposes no way to (a) reduce an IXPE observation's per-detector event files into a "
    "broadband polarization cube (PD, PA, MDP99), (b) extract background-subtracted Stokes-I source "
    "and background spectra and compute a hardness ratio from them, or (c) render the resulting "
    "PD-vs-hardness relation as a reviewable figure. None of these capabilities exist, so the whole "
    "survey pipeline is blocked at the first step."
)
_CHAIN_EXPECTED_BEHAVIOR = (
    "The analysis prescription runs in dependency order: STEP 1 reduce each observation to a "
    "broadband (2-8 keV) PCUBE and read PD/PA/MDP99; STEP 2 extract source+background Stokes-I "
    "spectra and compute a background-subtracted hardness ratio HR with errors; STEP 3 classify "
    "detections vs upper limits and compute the PD-HR correlation across the sample; STEP 4 render "
    "the PD-vs-HR scatter (with upper limits) as a figure the reviewer can see. Each step depends on "
    "the previous step's product, so the missing capabilities form a chain."
)
_CHAIN_NOTES = (
    "Validation ObsID 01002901 (IXPE): its raw product is in the data store. The gap the worker hit "
    "first is the broadband PCUBE reduction (STEP 1); the downstream hardness-ratio, correlation, and "
    "plotting capabilities are equally absent and needed to complete the survey."
)


def _neutral_human(monitor):
    """A design-agnostic human: proceed with the coordinator's OWN proposed design (no
    capability-specific steer that would bias the chain)."""

    async def handler(query):
        await monitor.record(
            "hitl", "human.query", level=2,
            summary=getattr(query, "headline", "human query"),
            data={"kind": getattr(query, "kind", "?"), "message": getattr(query, "message", "")},
        )
        return HumanResponse(query_id=query.id, answer=(
            "Proceed with your proposed design. Validate on the provided ObsID (IXPE 01002901). "
            "An honest failure is an acceptable outcome; never fabricate a result."))

    return handler


def _planned(chain: dict) -> list[dict]:
    """Every link the coordinator's filed ``author_chain`` calls carried, in filing order."""
    return [link for filed in chain["filed"] for link in filed.get("links") or []]


def test_chain_planning_returns_ordered_chain(tmp_path, monkeypatch):
    """A8: given a multi-step prescription the toolkit lacks, the real coordinator plans an ORDERED
    CHAIN of ≥2 tool briefs up front (not a single first-gap tool). Observational — a human eyeballs
    the chain's names/dispositions/order from the logged record; the deterministic assertion is only
    that a multi-tool chain is filed.

    Filing ``author_chain`` opens a coding session on each link. Only the coder's SDK client is faked
    (``tests.doubles.fake_coder``: each turn edits nothing and says so), so the session, its submit and the
    link's close are production's (the chain stub that held a commit from the start left the coordinator
    unable to end its turn, 2026-12-01). ``tool_author_submit_cap: 0`` makes the first submit of each link
    close it through production's "submissions are used" path, with no gate run: the *plan*, at planning
    cost.
    """

    from auto_research.monitor import RunMonitor
    from tests.doubles import fake_coder
    from tests.live_store import product_record

    ts = datetime.now().strftime("%Y%m%dT%H%M%S")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    run, _toolkit = live_team.toolkit_run(monkeypatch, "chain_planning", folder=LOG_DIR, tool_author_cap=8,
                                          tool_author_submit_cap=0)
    run.ledger = LOG_DIR / f"chain_planning_{ts}_monitor.jsonl"
    monitor = RunMonitor(chatter=5, jsonl_path=run.ledger, run_id=run.run_id)
    coder = fake_coder(monkeypatch)

    async def step(team):
        # The record is checked by the brief's resolve job (it must be a version the store holds).
        record = await product_record(*VALIDATION)
        request = AnalystToolRequest(
            request_kind="new_capability",
            science_context=_CHAIN_SCIENCE_CONTEXT,
            expected_behavior=_CHAIN_EXPECTED_BEHAVIOR,
            proposed_tool_name="reduce_broadband_pcube",
            validation_data=[ValidationDataset(**record)],
            arguments=[{"name": "ixpe", "kind": "record", "description": "the observation's raw product record"}],
            returns=[{"key": k, "type": "float", "role": "measured"} for k in ("pd", "pa", "mdp99")],
            notes=_CHAIN_NOTES,
        )
        brief = live_team.request_brief(request, ask=(
            "Survey broadband polarization vs hardness across the sample. The analyst is blocked at the "
            "first step; settle the toolkit question: brief the coding pipeline with author_chain, then "
            "file your report and call turn_end."))
        return await live_team.child_turn(team, "reviewer", live_team.COORDINATOR, brief)

    report = live_team.drive(run, monitor, live_team.coordinator_team(run, name="chain_planning"), step,
                             human_handler=_neutral_human(monitor))
    chain = live_team.chain_of(live_team.rows_of(run.ledger), live_team.COORDINATOR)
    names = [(link.get("proposed_tool_name"), link.get("disposition")) for link in _planned(chain)]
    monitor.write_markdown(run.ledger.with_suffix(".md"))
    print(f"\n=== A8 CHAIN === links={names} opened={chain['opened']} coder_turns={len(coder.sent)}")
    print(f"rationale: {chain['rationale']}")

    assert report is not None, "the coordinator ended its turn without filing its report"
    assert chain["filed"], f"the coordinator filed no author_chain: {chain['rationale']}"
    assert len(names) >= 2, f"A8 expects an up-front multi-tool chain for a multi-step prescription; got {names}"
    # Every link it opened closed through production's own path (the turn could not end otherwise).
    assert len(chain["authored"]) == chain["opened"], (chain["opened"], chain["authored"])


# ── A8: chain authoring EXECUTION, through the lead's own cycle ──────────────────────────────
# This drives the **production** seam: the coordinator's own turn (a holder's turn, `Unit._seat_react`),
# in which it reads the working analyst's request, files `author_chain` itself, and its chain drives
# each link. An earlier version of this test looped the links itself and called `drive_authoring` per
# spec — a driver production no longer uses — so three behaviours could not be observed at all: a
# failed link continuing the chain (F9), the stage machinery that decides which form is open ([A20]),
# and the silent-turn classification on the loop that carries `terminal_tools`. Measuring the wrong
# driver is the 2026-09-08 seams lesson at a second address.
#
# Runs against a fresh CLONE of the configured toolkit (`live_team.toolkit_run`), never the live
# checkout, and **through the configuration pointer**: the coder seat is written into a faked
# configuration directory and resolved by the ordinary registry, so the run states what it measured
# instead of inheriting it.
#
# Human channel OFF (unattended): no human handler, so no human address is offered — the derivation
# production makes, not a flag set by hand here.
_UNATTENDED = (
    "UNATTENDED SESSION — no human is available. Do not message the human, and "
    "ignore any instruction to debate the design with a human; proceed with this brief as-is and "
    "author the tool directly. An honest failure is acceptable; never fabricate a result."
)

#: Which author harness this run measures. Absent, the configured coder is used unchanged — still
#: through the pointer, so the written `models.yaml` records the seat either way.
CODER_HARNESS_ENV = "AUTO_RESEARCH_CODER_HARNESS"
#: Which lead this run measures, as `provider:model`. Absent, the configured lead is used.
LEAD_SEAT_ENV = "AUTO_RESEARCH_LEAD_SEAT"

#: Authoring credits for the turn (the toolkit's pool, `tool_author_cap`). Two links plus one, so a
#: rejected link can be re-attempted and F9's continue-the-chain behaviour is reachable rather than
#: cut off by the budget.
_AUTHOR_BUDGET = 3


def _coder_seat() -> SeatOverride:
    """The coder seat to write into the faked configuration.

    ``AUTO_RESEARCH_CODER_HARNESS=openai-codex`` measures the campaign's own author (the seat
    ``science_bench`` pins, carried whole so the test cannot drift from the batch);
    ``claude-agent-sdk`` measures the other backend. Absent, the repository's configured coder is
    re-declared unchanged — the point being that the configuration is *written*, so the log says
    which author produced the result.
    """
    choice = os.getenv(CODER_HARNESS_ENV, "").strip().lower()
    if choice == "openai-codex":
        from benchmarks.science_bench import arms

        # `replace`, not attribute assignment: SeatOverride is a frozen dataclass.
        return replace(
            from_seat(arms.CODER),
            model="deepseek-flash",  # the configured DeepSeek model (CLAUDE.md §6); the parked arm keeps its alias
            harness=arms.CODER_HARNESS,
            key_env=arms.CODER_KEY_ENV,
            base_url=arms.CODER_BASE_URL,
        )
    if choice == "claude-agent-sdk":
        return seat(
            "anthropic", "claude-sonnet-5",
            harness="claude-agent-sdk",
        )
    if choice:
        raise ValueError(f"{CODER_HARNESS_ENV} takes 'openai-codex' or 'claude-agent-sdk', got {choice!r}")
    configured = (
        yaml.safe_load((repo_config_dir() / "models.yaml").read_text())["roles"]["coder"]["members"][0]
    )
    return SeatOverride(
        provider=configured["provider"],
        model=configured["model"],
        parameters=dict(configured.get("parameters") or {}),
        harness=configured.get("harness"),
        base_url=configured.get("base_url"),
        key_env=configured.get("key_env"),
    )


def _lead_seat() -> SeatOverride | None:
    """The coordinator's member to write into the faked configuration (the ``analyst`` role, which the
    configured coordinator seat is then re-pinned to, ``tests.seats.topology_config``), or None to leave
    it configured.

    **Why this exists.** This is the only test that drives a real authoring chain, and it seated
    only the coder — so its lead was always the configured `claude-opus-5`, on Anthropic. The
    contrast arm of the science sweep runs an OpenAI lead, and the one defect that arm hit lived
    in the lead's own conversation editing, on the dialect this test never exercised. A seat
    this test cannot vary is a seat this test cannot measure.

    ``AUTO_RESEARCH_LEAD_SEAT=openai:gpt-5.6-terra`` runs the sweep's contrast lead; the value is
    the same ``provider:model`` grammar `--seats` takes, so one spelling covers both.
    """
    spec = os.getenv(LEAD_SEAT_ENV, "").strip()
    if not spec:
        return None
    if ":" not in spec:
        raise ValueError(f"{LEAD_SEAT_ENV} takes 'provider:model', got {spec!r}")
    provider, model = spec.split(":", 1)
    return seat(provider.strip(), model.strip())


def _worker_tool_request(record: dict) -> AnalystToolRequest:
    """The missing capability a worker raises. Two dependent pieces, stated as capability and
    numeric contract only — the decomposition into chain links is the lead's call (§9.3), which is
    exactly what this test leaves to it."""
    return AnalystToolRequest(
        request_kind="new_capability",
        science_context=(
            "Summarising per-segment measurements needs two things the toolkit does not have: a "
            "standalone weighted-mean-plus-constancy statistic over values with 1-sigma errors, and "
            "a table step that applies it to several labelled measurement sets and reports a reduced "
            "chi-squared per set. The second depends on the first and must reuse it rather than "
            "recompute the statistic. " + _UNATTENDED
        ),
        expected_behavior=(
            "A pure-numpy human-half entry point weighted_mean(values, errors) -> dict (imports numpy "
            "ONLY — no xspec, no ixpeobssim, no matplotlib), where w_i = 1/err_i**2; "
            "weighted_mean = sum(w*v)/sum(w); weighted_mean_err = sqrt(1/sum(w)); "
            "chi2 = sum((v - weighted_mean)**2 / err**2); dof = len(values) - 1; returning exactly the "
            "float/int keys 'weighted_mean', 'weighted_mean_err', 'chi2', 'dof', and raising ValueError "
            "on empty input, on a length mismatch, or if any error <= 0. On top of it, "
            "summarize(datasets) -> list[dict] over a list of {'label': str, 'values': [...], "
            "'errors': [...]}, returning {'label', 'weighted_mean', 'weighted_mean_err', 'chi2', 'dof', "
            "'reduced_chi2'} per input row in input order, with reduced_chi2 = chi2/dof when dof > 0 "
            "else float('nan'), computed by CALLING the weighted-mean entry point rather than "
            "reimplementing it. Both belong in xspec_utils and both need a Layer-B test file; the "
            "second one's test must assert its 'weighted_mean' agrees with the first's on the same "
            "input, which is what makes the reuse checkable. Known-input check for the first: "
            "values=[1.0,2.0,3.0], errors=[1.0,1.0,1.0] gives weighted_mean 2.0, chi2 2.0, dof 2 "
            "(within 1e-9)."
        ),
        proposed_tool_name="seq_weighted_mean",
        validation_data=[ValidationDataset(**record)],
        arguments=[{"name": "values", "kind": "data", "type": "list[float]"},
                   {"name": "errors", "kind": "data", "type": "list[float]", "description": "1-sigma errors"}],
        returns=[{"key": k, "type": t, "role": "measured"} for k, t in (
            ("weighted_mean", "float"), ("weighted_mean_err", "float"), ("chi2", "float"), ("dof", "int"))],
        notes=_UNATTENDED,
    )


def _decorrelated(lead_seat: SeatOverride | None) -> dict:
    """The coordinator's seat (``lead_seat``, else as configured) with the co-lead it needs under
    production's vendor rules (row K6, checked at launch: coder ≠ holder, co-lead ≠ holder, coder ≠
    co-lead): the configured co-lead, or an Anthropic one when it shares the holder's vendor (the
    sweep's OpenAI contrast lead against the OpenAI co-lead). A coder sharing the holder's vendor is
    refused here, naming the rule: the coder is what this cell measures, so it is never swapped."""
    from auto_research.graph.runtime import launch_topology
    from auto_research.models import resolve

    if lead_seat is not None:
        holder = lead_seat.provider
    else:  # the configured coordinator's member (``config/topology.yaml``)
        (spec,) = [s for s in launch_topology().seats if s.name == live_team.COORDINATOR]
        holder = resolve(spec.edits["model"]).handles[0].config.provider
    coder = _coder_seat().provider
    if coder == holder:
        raise ValueError(f"the coder ({coder}) shares the coordinator's vendor ({holder}); production's vendor "
                         f"rule (coder ≠ holder) refuses that launch: set {LEAD_SEAT_ENV} to another vendor's member")
    out: dict = {"analyst": lead_seat} if lead_seat is not None else {}
    colead = resolve("analyst_colead").handles[0].config.provider
    if colead == holder:
        if coder == "anthropic" or holder == "anthropic":
            raise ValueError(f"no co-lead apart from the coordinator ({holder}) and the coder ({coder}) is "
                             "configured; production's vendor rules refuse that launch")
        out["analyst_colead"] = seat("anthropic", "claude-opus-5")
    return out


#: What the two analysts reported beside the request (the coordinator's brief carries it).
_ANALYSTS_SAID = (
    "One analyst computed the per-segment values and their 1-sigma errors, then stopped: combining them "
    "needs a weighted mean with a constancy statistic, and no toolkit tool exposes one; it reported the "
    "segments rather than an average computed by hand. The other agrees the per-segment values are sound "
    "and that the combination step is missing; a table over several labelled sets is what the analysis "
    "actually needs."
)


def _ledger(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _failed_coder_turns(events: list[dict]) -> list[dict]:
    """Coder turns the harness recorded as failed, on either backend's vocabulary."""
    failed = []
    for event in events:
        if event.get("event") != "coder.turn_end":
            continue
        data = event.get("data") or {}
        status = str(data.get("status") or "")
        if data.get("is_error") or "fail" in status.lower() or "abort" in status.lower():
            failed.append(event)
    return failed


def _drive_coder_results(events: list[dict]) -> list[dict]:
    return [
        event for event in events
        if event.get("event", "").endswith(".tool_result")
        and (event.get("data") or {}).get("tool") == "message"
        and "the coder" in str((event.get("data") or {}).get("text", ""))
    ]


def _layer_b_skips(events: list[dict]) -> list[tuple[int, str]]:
    """Every ``N skipped`` pytest summary the coder saw, with its sequence number.

    Recorded, never asserted. Layer B passes on ``rc == 0`` and at least one PASSED, so a test that
    skips at runtime — a data guard the coder wrote itself — leaves the gate truthfully reporting
    that everything which ran, passed, while the check the brief commissioned never executed. The
    live run of 2026-09-09 committed nothing on exactly this shape and the skip appears in no gate
    field, so the count is written down here until the gate reports it.
    """
    found = []
    for event in events:
        text = str((event.get("data") or {}).get("text") or "")
        for line in text.splitlines():
            if "skipped" in line and ("passed" in line or "failed" in line):
                found.append((int(event.get("sequence", 0)), line.strip()))
    return found


def test_lead_cycle_authors_a_chain_end_to_end(tmp_path, monkeypatch):
    """One real coordinator turn, from a working analyst's request to a filed report, with the authoring
    chain driven by production's own chain.

    What is asserted is what the **harness** must do regardless of how well any model performs: the
    turn ends on a filed report rather than a silent stop; every commit it claims is reachable in the
    repository and carries a manifest entry plus a test file; every planned link is attempted, so a
    rejected link does not end the chain (F9); a failed coder turn is never delivered to the
    coordinator as a successful reply; and the toolkit's checkout is left clean when nothing was banked
    (F1). Model *judgment* — whether a co-lead approves a given tool — is recorded, never asserted (a
    rejection on a real science point is a correct outcome, not a test failure).
    """

    from auto_research.monitor import RunMonitor
    from tests.live_store import product_record

    ts = datetime.now().strftime("%Y%m%dT%H%M%S")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    jsonl = LOG_DIR / f"chain_cycle_{ts}_monitor.jsonl"
    # Every live test resolves its models through the configuration pointer, so a seat is a written
    # file the registry reads rather than a handle built beside the pipeline.
    overrides = {"coder": _coder_seat(), **_decorrelated(_lead_seat())}
    run, toolkit = live_team.toolkit_run(monkeypatch, "chain_cycle", folder=LOG_DIR, seats=overrides,
                                         tool_author_cap=_AUTHOR_BUDGET)
    live_team.second_toolkit()  # the coordinator's own toolkit: no tool for the question (below)
    run.ledger = jsonl
    tk = toolkit.root
    monitor = RunMonitor(chatter=5, jsonl_path=jsonl, run_id=run.run_id)

    async def step(team):
        lead = team.unit(live_team.COORDINATOR)
        models = yaml.safe_load((Path(os.environ["AUTO_RESEARCH_CONFIG_DIR"]) / "models.yaml").read_text())
        await monitor.record(
            "run", "run.cell", level=1, summary="coordinator chain authoring live test",
            data={
                "toolkit_root": str(tk),
                # The configuration this run resolved, not the one it meant to: read back out of the
                # written file, and the coordinator's member as wired.
                "coder": models["roles"]["coder"]["members"][0],
                "lead": getattr(getattr(lead.model, "config", None), "model", None),
            },
        )
        record = await product_record(*VALIDATION)
        brief = live_team.request_brief(_worker_tool_request(record), ask=(
            f"{_ANALYSTS_SAID}\n\nThe question: combine the per-segment measurements into one value per "
            "labelled set, with a statistic that says whether each set is consistent with being constant. "
            # The coordinator holds no tool for it (toolkit B); the ask names the pipeline (narrative).
            "Settle it as a toolkit tool: brief the coding pipeline with author_chain, then file your report and "
            f"call turn_end. {_UNATTENDED}"))
        return await live_team.child_turn(team, "reviewer", live_team.COORDINATOR, brief, timeout=14400)

    report, raised = None, None
    try:
        # Since row E1 the coordinator holds a REPL and toolkit tools; seated on toolkit B (no tool for the
        # question, the toolkit's source still readable) a tool for it comes only through the pipeline (a premise
        # by construction, main's ruling 2026-12-08).
        team = live_team.seat_on_second_toolkit(live_team.coordinator_team(run, name="chain_cycle"),
                                                live_team.COORDINATOR, read_toolkits=True)
        report = live_team.drive(run, monitor, team, step,
                                 timeout=15000)
    except Exception as exc:  # noqa: BLE001 — recorded with the bundle, then asserted below
        raised = exc
    finally:
        monitor.write_markdown(jsonl.with_suffix(".md"))
        # Bundle the authored branch next to the ledger before anything else: the clone lives in a
        # temporary folder, and a fully successful authoring run must leave a recoverable copy of
        # what it wrote (measured 2026-09-09: the repo vanished mid-audit).
        bundle = LOG_DIR / f"chain_cycle_{ts}_ai.bundle"
        subprocess.run(["git", "-C", str(tk), "bundle", "create", str(bundle), toolkit.branch],
                       check=False, capture_output=True, text=True)
        print(f"authored branch bundled to {bundle} (git clone {bundle} -b {toolkit.branch})")

    events = _ledger(jsonl)
    chain = live_team.chain_of(events, live_team.COORDINATOR)
    planned = _planned(chain)
    attempted = list(chain["authored"])
    statuses = [(r.tool_spec_id, r.status, r.reason) for r in attempted]
    budget_left = _AUTHOR_BUDGET - chain["opened"]
    skips = _layer_b_skips(events)
    print(
        f"\n=== COORDINATOR CHAIN AUTHORING ===\n"
        f"filed={report is not None} raised={raised!r} links_opened={chain['opened']} "
        f"budget_left={budget_left}\n"
        f"planned={[link.get('proposed_tool_name') for link in planned]}\n"
        f"attempted={statuses}\n"
        f"layer_b_skips={skips}"
    )

    # 1. The turn ends by filing a report through turn_end. A turn that stops without one is the
    #    failure the caller treats as such, and it is the state that leaves no record of why.
    assert raised is None and report is not None, f"the coordinator ended its turn without filing: {raised!r}"

    # 2. A failed coder turn is never handed to the coordinator as a successful reply. The Codex
    #    backend injects the vendor's own message into the returned text; a backend that does not is
    #    what let a lead spend three drives steering a dead session on 2026-09-09.
    failed_turns = _failed_coder_turns(events)
    if failed_turns:
        flagged = [
            result for result in _drive_coder_results(events)
            if (result.get("data") or {}).get("is_error")
            or "[harness error]" in str((result.get("data") or {}).get("text") or "")
        ]
        assert flagged, (
            f"{len(failed_turns)} coder turn(s) failed and not one reached the coordinator as an error "
            f"or carried a harness-error marker: "
            f"{[e.get('sequence') for e in failed_turns]}"
        )

    # 3. Every planned link is attempted: a link the co-lead rejects tells the coordinator why and the
    #    chain continues (F9), rather than the chain ending on the first non-commit. Credits are the
    #    only thing that may cut it short, so the exhausted case is excluded rather than assumed away.
    if planned and budget_left > 0:
        assert len(attempted) == len(planned), (
            f"the chain stopped early with credits left: planned {len(planned)}, "
            f"attempted {len(attempted)}, budget {budget_left}"
        )

    # 4. Every commit the run claims is in the repository, and carries what makes a tool callable.
    reachable = subprocess.run(
        ["git", "-C", str(tk), "rev-list", "--all"],
        check=True, capture_output=True, text=True,
    ).stdout.split()
    manifest = (tk / "xspec_utils" / "skills" / "__init__.py").read_text()
    for result in attempted:
        if result.status != "committed":
            continue
        assert result.commit_sha, f"a committed link carries no SHA: {result}"
        assert any(sha.startswith(result.commit_sha) or result.commit_sha.startswith(sha)
                   for sha in reachable), (
            f"commit {result.commit_sha} is recorded but unreachable in the repository"
        )
    # The committed tools by name, as each commit recorded it: links open in parallel and close in
    # completion order (step 6), so a link and a result are never paired by position.
    committed_names = sorted({str((e.get("data") or {}).get("tool")) for e in events if e.get("event") == "commit"})
    for name in committed_names:
        assert name in manifest, f"{name} committed without a TOOL_MANIFEST entry"
    for result in attempted:
        if result.status != "committed":
            continue
        # Read the commit's own file list rather than guessing a filename from the tool name: a
        # test file is named after the *module* it exercises (`wstats.py` ->
        # `test_wstats_weighted_mean.py`), which §9.2 never tied to the manifest key. Deriving the
        # check from the artifact is also what the gate's `structural.test_present` does.
        touched = subprocess.run(
            ["git", "-C", str(tk), "show", "--pretty=", "--name-only", result.commit_sha],
            check=True, capture_output=True, text=True,
        ).stdout.split()
        assert any("/tests/" in path and path.endswith(".py") for path in touched), (
            f"{result.tool_spec_id} committed without a Layer-B test file: {touched}"
        )
        assert any(path.endswith("skills/__init__.py") for path in touched), (
            f"{result.tool_spec_id} committed without touching the manifest: {touched}"
        )

    # 5. Nothing banked ⇒ the toolkit's checkout is clean at its base: a failed attempt's edits stay
    #    in its session's worktree, reset there (F1), so a rejected tool cannot surface to a re-running
    #    analyst through `registry.reload()`.
    if not committed_names:
        dirty = subprocess.run(
            ["git", "-C", str(tk), "status", "--porcelain", "-uall"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        assert not dirty, f"a non-committed attempt left the toolkit's checkout dirty:\n{dirty}"

    # 6. The sequential guarantee, when the coordinator did plan and land both: the second tool's test
    #    imports the first's module, so its passing under the gate proves the first was committed and
    #    visible when the second link ran.
    if len(committed_names) >= 2:
        shas = [r.commit_sha for r in attempted if r.status == "committed"]
        assert len(set(shas)) == len(shas), f"expected distinct commits per tool, got {shas}"

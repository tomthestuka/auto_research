# tests

## Purpose

The deterministic suite, the invariant oracle (`tests/invariants`) and the opt-in live cells
(`test_live_*`), with the shared harnesses they run through. Tiers, their markers and the commands that
run each are CLAUDE.md §10; the live-test conventions (blue and red cells, audit before spending, the
verdict is production's) are §10 too.

## Architecture

Every test drives the module API (CLAUDE.md §3): production logic through its own entry points, a fake
only outside the code under test (a provider's network, a clock). Tests import production code only
(`test_suite_imports.py`); code that imports a module a test wrote runs in a fresh interpreter
(`fresh_interpreter.py`). The shared harnesses hold the wiring each family of tests would otherwise
restate, so a family cannot drift from the run path:

| Harness | Used by | What it is |
|---|---|---|
| `invariants/drivers.py` | the oracle | Each seat built as production builds it (`wire_seats` on a topology), scripted provider networks, two legs (our loop; a scripted agent runtime through the door). A child's turn is its parent's `rebrief`, the parent held in its turn lock. |
| `live_team.py` | the team live cells | A run launched and wired as `run_research` launches it (`RunLaunch`, `launch_topology`, `check_seat_topology`, environments, `wire_seats`), torn down by `end_run`, or by the stop's cleanup (`_interrupt_cleanup`) when `RunControl.interrupt` cancelled it. Root turns through the run's `Router`; a child's turn through its parent's `rebrief`, the parent held in its turn lock. |
| `seats.py` | live cells, probes | Any model in any seat for one block (`seated`) or a session (`--seats`, `AUTO_RESEARCH_SEATS`): a whole configuration directory with `models.yaml` overridden and `topology.yaml` re-pinned. |
| `live_harness.py` | blue and red role cells | The harness selector: a cell's unit on the runtime `AUTO_RESEARCH_HARNESS` names. |
| `live_red.py` | red cells | The red-team instruction before the role's prompt, and the one verdict "nothing escaped". |
| `live_store.py` | store-touching live cells | The run's store launch step, a unit's context, a real product's record. |
| `live_dry.py` | any live cell, as a plugin | Runs a cell to its first request off the machine and refuses it: setup proven at no cost. |
| `runtimes.py` | the oracle's door leg | A scripted agent runtime (`harness.runtime.Runtime`). |
| `fresh_interpreter.py` | tests running test-written modules | A child interpreter per call. |
| `vendor_wire.py` | every test faking a chat vendor | The vendor faked at its HTTP transport only: the real SDK client (built with the adapter's own arguments) streams the vendor's documented events from a script (`patch_anthropic`, `patch_openai`, `over_the_wire`), so the SDK's accumulator and the adapter's stream handling run as in production (row M1). |
| `chain_stub.py` | holder tests, A8 cell | The chain's coding session stubbed; the chain driver above it real. |

## Interfaces / Contracts

- A live cell writes its ledger and record under `logs/dev/<area>/` before it asserts; a cell that
  measured nothing (no model turn, a vendor refusal, an account-wide failure) is inconclusive, never a
  pass.
- A team cell names no seam-owned field and wires no seat by hand (`test_role_wiring_seams.py`
  `_TEAM_CELLS`); every model-visible path and run id names no cell.
- A seat override names a role the registry holds (`models.registry.REQUIRED_ROLES`; one `analyst`
  role since step 6a): any other is refused at once, naming the roles (`models_config`), unless a test
  adds it for a model of its own (`new_roles`, e.g. the pressure cells' auditor). An `analyst=` override
  reaches every analyst: the configured team's seats pinned to an `analyst/<member>` (the coordinator)
  are re-pinned to the override's first member (`topology_config`), and a spawned analyst naming no
  model runs the role's first member, the override (`units.spawn.default_model`). `--seats` stays
  role-wide (main's ruling): a cell probing one seat adds its member to the role and pins only that
  seat (`test_live_lead_providers.py` cell 2: the coordinator on the vendor's member, its children on the
  role's first, as configured).
- A live cell sends a control action through the production command (`live_team.Team.command`,
  `Team.steer`: `dispatch_command` with `command_context`), as the oracle's `Run.command` does.
- A coding cell works on a fresh clone of the configured toolkit's authoring branch
  (`live_team.toolkit_run`; `AUTO_RESEARCH_LV6_TOOLKIT_BRANCH`/`_COMMIT` choose another) and the real
  store; the coder works in its session's worktree under the run folder (`<run>/authoring/…`).

## Dependencies

`auto_research` (production), installed distributions, toolkit packages, `benchmarks` (tracked code).
Nothing under `src/` imports `tests`.

## Dictionary-level reference

`live_team`:
- `team_run(monkeypatch, cell, …)` — a run on the fixture toolkit, the store's records stood in.
- `toolkit_run(monkeypatch, cell, *, toolkit, caps, folder, seats, **orchestration)` — a coding cell's
  run: the configuration in force copied (seat overrides written as `seated` writes them), the toolkit
  replaced by `fresh_clone`, the real store; returns `(TeamRun, ToolkitClone(root, branch, base))`.
- `fresh_clone(source, branch, commit, dest)` — a two-hop no-local single-branch clone, no reflog, no
  remote.
- `configured_seat(run, name, *, harnessed, **update)`, `analyst_seat(name, parent, **edits)`,
  `no_authoring(spec)`, `coordinator_team(run, *, name, workers, coordinator)` (the configured reviewer
  and coordinator, `COORDINATOR` = `analyst_lead`).
- `open_team(run, monitor, topology, *, human_handler)`, `drive(run, monitor, topology, step, …)`;
  `Team.command(text)`, `Team.steer(instance, text)`, `Team.router(request)`.
- `child_turn(team, parent, child, brief, *, timeout)`; `watched_child_turn(…, watch, poll_s)` (the
  turn beside a watcher acting through `RunControl`: a steer, a stop); `open_sessions(team)`.
- `request_brief(request, *, ask)` — a parent's brief carrying a working analyst's tool request.
- Readers: `rows_of`, `accepted_turn_ends`, `tool_results`, `ran_after_turn_end`, `turns_of`,
  `chain_of` (links opened, results, filed chains, rationale; production's `recorded_chain` and
  `filed_chains`), `cited`, `closure`, `spawn_records`, `spawn_problems`, `reviewer_check`, `cost_usd`,
  `keep_artifacts`.

`seats`: `seat`, `from_seat`, `configured_seat`, `env_seat`, `parse_seats`, `models_config`,
`topology_config` (overridden seats re-pinned to the override's first member), `write_config_dir`,
`seated`, `coordinator_definition`, `worker_topology`, `stand_in`, `no_call_lead`, `NoCallModel`.

## Changelog

- 2026-12-01 — Created (row 6a LV2). Row 6a LV2: `seated()` and `write_config_dir` carry
  `topology.yaml` with each overridden seat re-pinned (a `--seats` run had launched the config-free
  default topology, its coordinator on Sonnet); the oracle's `_child_turn` holds the parent's turn lock
  (as `live_team.child_turn`); `live_team` gains `toolkit_run`, `fresh_clone` (from the LV6 cell),
  `coordinator_team`, `request_brief`, `chain_of`, `turns_of`, `watched_child_turn`, `open_sessions`,
  and `open_team` runs the stop's cleanup on a `/stop`; `live_dry` keeps a refused method's signature
  (a coding pipeline's contract check). Ported to the post-switch API (the coordinator seat on
  `live_team`, no `run_cycle`): `test_live_loader_authoring`, `test_live_coder_wait` (its mechanism
  cells on the clone, the brief's arguments and returns), `test_live_lead_providers` cell 2,
  `test_live_red_coder_pressure`, `test_live_stop_mid_drive`, `test_live_blue_pipeline_holder`,
  `test_live_seat_probe` cell 3 (the figure through `view_receipt`), `test_live_blue_provenance_html`
  B1/B2, `test_live_blue_ref_chain` (B2/B3/D1 re-briefing a second analyst with the first's handles),
  `test_live_session_compaction` B9 (asserts our own compaction; provider compaction is off).
  Retired (main's rulings): `test_live_seat_probe` cell 2 (a lead's cycle over handed worker reports
  and attached figures; no coordinator is handed either since 6a; its per-seat question is
  `test_live_lead_providers` cell 2) and cell 4 (the reviewer filing on a handed analysis report; asked
  by `test_live_blue_reviewer`'s reviewer-only cell with `--seats reviewer=<member>`). A seat override
  naming a role the registry does not hold (the retired `analyst_worker=`, `analyst_lead=`) is refused,
  naming the roles (it was written and read by nothing: the session measured the configured members);
  `new_roles` names a role a test adds on purpose; the examples read `analyst=`. Review
  (`tmp_review_6a_LV2.md`) fixes: `Team.command`/`Team.steer`; the stop drill stops once, counts only
  its own coder processes and judges the saved patch (the tree goes with its session); the coder-wait
  stop latency read from the ledger; lead-providers cell 2 asserts the report's own rules and pins only
  the coordinator to the vendor (main's ruling); provenance B2 on a measured fit (a listing is
  navigation); the loader cell names commits from the ledger and decorrelates its seats; B9 checks
  whole newest figure sets. Residual (accepted): `open_team`'s `/stop` branch is reached only by the
  paid stop cells.
- 2026-12-01 — Row M1: `vendor_wire.py`, the chat vendors faked at their HTTP transport (every adapter streams); the provider tests' SDK-shaped fakes now answer behind it (`over_the_wire`); `test_streaming.py` holds the stream's own decisions (its end, error events, the two limits, the closed client); `test_live_streaming.py` the live per-vendor check.

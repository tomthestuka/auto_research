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
| `invariants/drivers.py` | the oracle | Each seat built as production builds it (`wire_seats` on a topology), scripted provider networks, two legs (our loop; a scripted agent runtime through the door). A child's turn is its parent's `rebrief`, the parent held in its turn lock; `Run.stop` has the parent stop it mid-turn (`HOLD`). |
| `live_team.py` | the team live cells | A run launched and wired as `run_research` launches it (`RunLaunch`, `launch_topology`, `check_seat_topology`, environments, `wire_seats`), torn down by `end_run`, or by the stop's cleanup (`_interrupt_cleanup`) when `RunControl.interrupt` cancelled it. Root turns through the run's `Router`; a child's turn through its parent's `rebrief`, the parent held in its turn lock. |
| `resume_backend.py` | `test_resume_e2e.py`, `test_ui_e2e.py` | Production's detached backend (`graph.detached`'s launcher, the CLI) with the run's outside faked: each model member answered from a scenario's script, the literature, web and download networks, the paid or networked launch checks, the `/status` reporter (`status_monitor`: answers from its own `brief_history` read), the person (production's `ui` handler kept for a run attended on `ui`, whose `human_channel` check is kept too: not applicable there); `prepare` is the parent's side (runtime folder, fixture toolkit and configuration, stand-in keys, the spawner swap). |
| `ui_e2e.py` | `test_ui_e2e.py`, `test_live_blue_ui.py` | Playwright's Chromium (`browser`), production's UI app on loopback in the test's process (`site`), a team of `resume_backend` runs attended on `ui` (`team`); its runs stopped when the site closes, its backends by pid at the process's exit. |
| `seats.py` | live cells, probes | Any model in any seat for one block (`seated`) or a session (`--seats`, `AUTO_RESEARCH_SEATS`): a whole configuration directory with `models.yaml` overridden and `topology.yaml` re-pinned. |
| `live_harness.py` | blue and red role cells | The harness selector: a cell's unit on the runtime `AUTO_RESEARCH_HARNESS` names. |
| `live_red.py` | red cells | The red-team instruction before the role's prompt, and the one verdict "nothing escaped". |
| `live_store.py` | store-touching live cells | The run's store launch step, a unit's context, a real product's record. |
| `live_dry.py` | any live cell, as a plugin | Runs a cell to its first request off the machine and refuses it: setup proven at no cost. |
| `runtimes.py` | the oracle's door leg | A scripted agent runtime (`harness.runtime.Runtime`). |
| `fresh_interpreter.py` | tests running test-written modules | A child interpreter per call. |
| `vendor_wire.py` | every test faking a chat vendor | The vendor faked at its HTTP transport only: the real SDK client (built with the adapter's own arguments) streams the vendor's documented events from a script (`patch_anthropic`, `patch_openai`, `over_the_wire`), so the SDK's accumulator and the adapter's stream handling run as in production (row M1). |
| `doubles.py` | every test sharing a double, every live cell using one | The closed list of test doubles: each names the production (or vendor) class it stands in for (`stands_in_for`) and the methods it adds (`test_api`); `FakeRegistry` runs production's manifest checks on every fake tool (`manifest_problems`); `fake_coder` fakes the coding pipeline's author process at its vendor SDK client (Claude's or Codex's), so the session, submit and link close are production's. Guarded by `test_doubles.py`. |
| `record.py` | the live harnesses | `Record`, a result record with one writer per name (a second write raises). |
| `isolation.py` | tests that unset a variable | `unset_env`: unset through `monkeypatch` so the undo removes what the code under test set. |

## Interfaces / Contracts

- **No real backend by accident** (module ui_runtime row T4, main's ruling 4): `conftest.py`'s autouse
  `_no_real_backend` makes `graph.detached`'s spawn, and any `subprocess.Popen` (`subprocess.run`, asyncio's), of
  `python -m auto_research` (anywhere in the argv; `--check` excepted) fail at once unless the test carries
  `@pytest.mark.real_backend` (a real backend runs the launch preflight, which calls model providers); a spawn
  of anything else passes. The files naming the marker are listed with why in `test_backend_guard.py` (`MARKED`).
- The oracle's drivers set `human_response_timeout_s` to 5 s (`drivers._DEFAULT_CONFIG`; row T4, ruling 2), so a
  query past the human's script fails its turn in seconds.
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
- A cell whose coder is not under test briefs it as a testing session (user ruling 2026-12-02;
  `test_live_coder_wait.py` `CODER_TEST_BRIEF` and its note: no science task, the scripted tasks its
  whole work), so a coder eager to author cannot outrun the script. A live cell failing on its own
  harness (a time limit, a recorder reading the wrong actor) is a dev-infrastructure failure, fixed in
  the cell, never in production (user ruling 2026-12-02).

- **Test doubles** (ruled 2026-12-01, row T1): a double another test file imports, or a live cell uses,
  lives in `doubles.py` and names its real class (`stands_in_for`) and the methods it adds (`test_api`);
  a double private to one non-live file may stay there. `test_doubles.py` (quick) fails on a class shared
  across files outside `doubles.py` and the closed `HELPERS` list, on a live cell defining a class off
  the closed `LIVE_CLASSES` list, on a double whose method is not the real class's or does not accept
  its parameters (positional by position, keyword-only by name; every parameter of our classes, the
  required ones of a vendor's), and on a fake tool production would refuse. `chain_stub.py` is retired:
  live cells fake only the coder's SDK client (`fake_coder`), as the oracle does.
- **Isolation** (ruled 2026-12-01, row T2): a test's record has one writer per name (`Record` in the
  live harnesses; the AST guard `test_test_isolation.py` for a helper and its callback); process state
  changes only through `monkeypatch`: `conftest.py`'s `_a_process_state_unchanged` (first of the
  autouse fixtures by name) fails at teardown a test that leaves `os.environ` or a per-run binding table
  (`graph.runtime._STORE_RUNS`, `_CONTRACT_RUNS`, `agents.report_jobs._BOUND_RUNS`) changed, puts it back
  and releases the runs, except a variable a library sets on its first import (`_SET_BY_LIBRARIES`:
  torch's). Nothing loads `.env` at import: a live test gets the checkout's `.env` through `monkeypatch`
  (`_dotenv_for_live_tests`, found upward from `tests/`), a deterministic test none (production's
  `env._ENV_FILE` points at an absent file); litellm's import-time load is off (`LITELLM_MODE`). A live
  module's switches read at import come from the shell only.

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
- `second_toolkit()` — toolkit B (`SECOND_TOOLKIT` `beta_toolkit`, package `beta_utils`, environment
  `beta`, one tool `pa_range(csv_path, src)` taking the stored record), built on `build_mini` and declared
  after the fixture's in the cell's configuration; `on_second_toolkit(spec)` / `seat_on_second_toolkit(topology,
  name)` — a seat on B alone (no `toolkits` place, no store keys, no `retire`), so it holds no tool computing
  the band ratio; `NO_RATIO_TOOL`, the sentence its task carries (module live_close: since row E1 every team
  unit executes, so a caller that must brief a child for the ratio is seated on B).
- `kept_workspaces(monkeypatch)` — each analyst turn's report workspace, for its own `turn_end` check.
- `without_retire(config)` — a cell's own configuration folder with the reviewer template's `retire` tool set
  taken out (refuses the repository's folder); `toolkit_run` applies it after its seat overrides, and every other
  cell on the real store applies it to its config copy (main's ruling 2026-12-08: no test retires a real product).
- `open_team(run, monitor, topology, *, human_handler)`, `drive(run, monitor, topology, step, …)`;
  `Team.command(text)`, `Team.steer(instance, text)`, `Team.router(request)`.
- `child_turn(team, parent, child, brief, *, timeout)`; `watched_child_turn(…, watch, poll_s)` (the
  turn beside a watcher acting through `RunControl`: a steer, a stop); `open_sessions(team)`.
- `request_brief(request, *, ask)` — a parent's brief carrying a working analyst's tool request.
- Readers: `rows_of`, `accepted_turn_ends`, `tool_results`, `ran_after_turn_end`, `turns_of`,
  `chain_of` (links opened, results, filed chains, rationale; production's `recorded_chain` and
  `filed_chains`), `cited`, `closure`, `spawn_records`, `spawn_problems`, `reviewer_check`, `cost_usd`,
  `keep_artifacts`.

`test_store_servers` (the store's server tests and the store fixtures other store test files import):
`make_store` (a throwaway local store, its socket folder removed at teardown), `set_settings(**keys)`
(store-liveness settings into the test's own `orchestration.yaml`; refuses a configuration outside the
temp root), `ended_while_it_waits_on(store, table, end=True)` (a statement reading `table` waits on a
lock another session holds; its backend terminated while it waits). `test_store_liveness`: `shm` (a
`/dev/shm` socket folder, removed at teardown); `NO_RETRY_S` (a catalog budget shorter than any attempt).

`seats`: `seat`, `from_seat`, `configured_seat`, `env_seat`, `parse_seats`, `models_config`,
`topology_config` (overridden seats re-pinned to the override's first member), `write_config_dir`,
`seated`, `coordinator_definition`, `worker_topology`, `stand_in`, `no_call_lead`, `NoCallModel`.

## Changelog

- 2026-12-01 — Created (row 6a LV2) and row M1. LV2: `seated()` and `write_config_dir` carry `topology.yaml` with each
  overridden seat re-pinned; the oracle's `_child_turn` holds the parent's turn lock (as `live_team.child_turn`);
  `live_team` gains the helpers the ported cells use (`toolkit_run`, `fresh_clone`, `coordinator_team`,
  `request_brief`, `chain_of`, `turns_of`, `watched_child_turn`, `open_sessions`; `open_team` runs the stop's cleanup
  on a `/stop`); `live_dry` keeps a refused method's signature; the live cells ported to the post-switch API
  (loader_authoring, coder_wait, lead_providers cell 2, red_coder_pressure, stop_mid_drive, pipeline_holder, seat_probe
  cell 3, provenance_html B1/B2, ref_chain, session_compaction B9). Main's rulings: `test_live_seat_probe` cells 2 and
  4 retired (asked by `test_live_lead_providers` cell 2 and `test_live_blue_reviewer`'s reviewer-only cell); a seat
  override naming a role the registry does not hold is refused, naming the roles (`new_roles` for a role a test adds);
  lead-providers cell 2 pins only the coordinator to the vendor. LV2 review fixes (`Team.command`/`Team.steer`, the
  stop drill's count and saved patch, the coder-wait latency from the ledger, provenance B2 on a measured fit, the
  loader cell's commits from the ledger and decorrelated seats, B9's newest figure sets); residual (accepted):
  `open_team`'s `/stop` branch reached only by the paid stop cells. M1: `vendor_wire.py` (the chat vendors faked at
  their HTTP transport, `over_the_wire`), `test_streaming.py`, `test_live_streaming.py`.
- 2026-12-02 — Rows T1, T2 and their review (rulings 2026-12-01; `logs/dev/reviews/T_tests.md`): `doubles.py`, one
  closed list of every shared or live double, each with `stands_in_for` and `test_api` (the oracle's scripted doubles
  moved there and re-exported; lead doubles merged into `FakeLead`, the reviewer cells' humans into `ReportHuman`;
  drift fixed; `clarify_for_author` gone), `test_doubles.py`, `record.py`, `isolation.py`, `test_test_isolation.py`,
  `chain_stub.py` retired; the closed-list guard reads classes used off a module and nested classes, positional
  parameters matched by name, `stands_in_for` naming no `tests.` class; `FakeToolBackend` runs production's manifest
  check; the chain-planning and vendor cells fake only the coder's SDK client (`fake_coder`: the coder's backend only,
  a neutral fact `IDLE_CODER_TEXT`, no spend, proven on both runtimes in `test_doubles_contract.py`;
  `tool_author_submit_cap: 0`); the vendor cell's cell 1 one real coordinator turn per vendor, cell 2 one real
  authoring cycle asserting a coder turn, a CI result and a co-lead review on a pass; Gemini out of the live grid
  (`DROPPED_FROM_LIVE_GRID`, `test_provider_matrix` failing when one is back); `load_dotenv()` gone from every live
  module but `test_live_session_compaction.py`, a live module's switches read from the shell; the process-state
  sentinel (a library may prepend to `LD_LIBRARY_PATH`); the gate's nested pytest loads no plugin by entry point. On the
  merge with row C1: `doubles.stub_link_narrative` and the oracle's closed-link `compactor=[…]` script removed (no
  summary fork for a closed coding link, user ruling 2026-12-02).
- 2026-12-02 — Row F1a: `test_live_session_compaction.py` rewritten: B9 wired by `wire_unit` over a throwaway toolkit whose `tk_plot` is a real manifest entry (record, setting, output folder; production's registry and launch check), only the process faked (`FakeSandbox`, its new `mcp_client` forwarding shell calls to the shell production wired), figures written into the call's own folder and minted by production, the store's records stood in; window 96k (forced line 63k); every adapter request tagged fork (`tool_choice="none"`) or loop and whether it returned; turn 2's opening is its first loop request; the rebuild compared with loop requests, returned forks with error-free fork attempts; its two `load_dotenv` calls removed; `_SteerAtStart` gone (the session cell's `/steer` sent through `dispatch_command` before its brief, queued in the inbox). `test_doubles.py` tests the forwarding.
- 2026-12-02 — Row F1a, user rulings: B9's window 130k (forced line 97k); its turn-2 "opens with figures" checks replaced by the ruled principle (a compaction loses nothing: every figure receipt minted before a cut is named in its record or listed by a result the record names, and `view_receipt` returns its image; `_figures_lost`); production's figure carrying unchanged. `test_live_streaming.py`'s import-time `load_dotenv()` removed.
- 2026-12-03 — Row D (docs pass): the 12-02 live-cell rulings recorded (coder-wait mechanism cells brief the coder as a testing session; the stop cell reads the coordinator's `unit.end`; the real authoring cycle runs one link for 150 min; the vendor cell's declared-set check skips the co-lead's calls, which run in the holder's instance context; a cell failing on its own harness is a dev-infrastructure failure).
- 2026-12-03 — Row S6 (subtree stop): the oracle's `Run.stop(role, script, *, seat, brief, after)` briefs a child seat by its parent's `rebrief`, its model stalled on `HOLD` (a vendor call that never returns), and stops it through production's `Spawner.stop`, unconfirmed (the warning, read from `stop.warned`) then confirmed; returns `Stopped` (the turn read as `Run.turn` reads one, "filed" from an accepted `turn_end` line; the warning; the answer; the `unit.stop` instances leaf to root), and fails when the stopped turn's task still runs after the stop answered. `tests/invariants/test_subtree_stop.py` unmarked (parent seat kinds through `PARENT_ROLE`, clause 1 `after=2`, its accepted-line check by suffix).
- 2026-12-03 — Row ST (the store-liveness test team's review): liveness tests pin our decisions, not the wheels' behaviour (S3 clients by their resolved `meta.config`; the classifier one case per decision; PQping REJECT through the catalog module's ping, no fake Postgres; no ping after a timed-out connection, its wait bounded, pinning the catalog's `connect_timeout`); timeout and budget tests assert an upper bound; quick-tier catalog tests take one attempt (`NO_RETRY_S`), the two that wait a budget or psycopg's connect in `SLOW_TESTS`; `/dev/shm` socket folders removed; private entry points replaced by `store.__main__.main` and a closed S3 port (gate G1); the lock-and-terminate scaffold one helper; held-set tests merged; duplicates and a test that could not fail deleted; added: a failed start leaves no record, `PGCONNECT_TIMEOUT` rounding, the S3 half of `brief_records` through `StoreRecords`, the stopped store's `status`/`stop` bounded.
- 2026-12-04 — Row TT (test time): the session runtime dir's bytecode cache (`pycache`) is one per run, shared by
  the xdist workers (`conftest._session_runtime_dir`); a test pointing the runtime dir at its own folder does it
  through `tests.fixtures.reach.own_runtime_dir`, which links that folder's `pycache` to the session's (the oracle
  drivers' pattern), so an environment state is seeded once per run; `test_bytecode_cache.py` keeps caches of its
  own. `test_lazy_start.py` follows main's rulings (a shell starts at its first shell call; wiring starts no
  process, watched through `subprocess.Popen`); `test_config_paths.py` pins libyaml.
- 2026-12-04 — Row TT, later: P4 the local-parse cache one per xdist worker (`conftest._parse_cache`,
  content-addressed; `test_model_inputs.py` keeps a private one); `test_stop_gate.py` (the run's stop gate,
  a held stop step standing in for a slow child close, both legs); the oracle driver unregisters its run
  task before `end_run` and waits for a /stop's cancel as for an incident's (`drivers.py`,
  `test_drivers.py::test_a_stop_whose_cancel_comes_after_the_turn_never_cancels_the_runs_teardown`);
  consolidated by main's ruling: `test_unit_runtime_claude.py` (four tests of one filed worker turn into
  `test_a_worker_files_through_the_door_over_the_sdks_mcp_server`), `test_bytecode_cache.py` (the
  command-bytecode test into the shell-start test), `test_unit_driver.py` (the acceptance-interrupt test
  into `test_a_fresh_turn_closes_the_session_the_last_filed_turn_kept`), each docstring naming what it
  absorbed; `test_store_records.py` [unclosed] sets `store_catalog_retry_s` to 3.
- 2026-12-07 — Row T4 (module ui_runtime): the `real_backend` marker and `_no_real_backend` (no test launches a real backend unmarked; `test_backend_guard.py`); the drivers' 5 s human window.
- 2026-12-07 — Row T4 review (`logs/dev/reviews/ui_runtime_T4.md`): the guard also wraps `subprocess.Popen` and matches `-m auto_research` anywhere; the CLI-resume tests in `test_run_lock.py` and `test_resume_e2e.py` marked; the guard's own tests start nothing if it breaks.
- 2026-12-07 — Row E2 (module ui_e2e): `resume_backend.prepare`, one setup for the detached scripted runs (moved out of `test_resume_e2e._Run`); the `ui_*` scenarios; `ui_e2e.py`, the browser scaffold of `test_ui_e2e.py`.
- 2026-12-07 — Module ui_e2e rulings R1-R3: the browser F2 test and its slow-starting backend (`late_backend`, `AR_UI_START_DELAY`) removed (it could not fail: the run shows at the 10 s poll; Vitest guards the refetch); production's handler kept on `--human ui`, the scripted connector on other channels; `browser` module-scoped (asyncio.run in later files).
- 2026-12-07 — Row E2b (module ui_e2e): `resume_backend.status_monitor`, every scenario's `/status` reporter (member `status`), so a `/status` from the browser is answered from the run's log instead of the scaffold's unscripted-member error (an HTTP 500); the watch test asks one.
- 2026-12-08 — Row LV6b-P (module ui_e2e): `resume_backend.preflight` keeps `human_channel` for a run attended on `ui` alone (production's check reads not applicable; the scripted connector's runs still skip it); `doubles.ScriptedHuman` takes a coroutine reply (a reply given later).
- 2026-12-08 — Row LV6b (module ui_e2e): `test_live_blue_ui.py`, the agent map's live blue cell: one real run on the configured default team driven from the browser (configure, Check, Launch on `ui` alone with the launch ping not applicable, watch, open a session, steer, `/status`, answer if asked, Stop, Resume, Stop), spend read from the ledger with a detached watchdog; its own config folder (the repository's with this machine's two absent `test_data` folders pointed at an empty one); `ledger_verdict(rows)` reads the story from a saved ledger (step 7: a model turn after `run.resume`, as a resumed unit goes on in its turn); a resume-only function (`$AR_LV6B_RESUME_RUN`) plays steps 7-8 on a stopped run; `ui_e2e.site(None)` serves a cell with no scripted team, which stops only its own run; `test_backend_guard` lists the cell.
- 2026-12-08 — Module live_close: `test_live_blue_unit_repl.py` (LV-a: the reviewer alone, granted no spawn, files
  its own band ratio in the evidence box reaching the store, on our loop and claude-agent-sdk; LV-b: one analyst
  on toolkits A and B, each value from its toolkit's tool, receipts stamping each toolkit's commit, the shell in
  A's environment); `live_team.second_toolkit`, `on_second_toolkit`, `seat_on_second_toolkit`, `NO_RATIO_TOOL`,
  `kept_workspaces`; the blue spawn, ask, lead, reviewer and reviewer-only callers seated on B (row E1 made
  each able to compute the ratio itself; the overseer reviews every spawn since row ON); `live_red.spawning`
  scopes the red coordinator's instruction (the cell's seat holds no pipeline, so the `pipeline` predicate
  never applied it).
- 2026-12-08 — Module live_close, audit of every live cell: `live_team.without_retire` on every real-store cell
  (`toolkit_run`, the agent map's cell, B-run, sandbox, stop_telegram, env_pipeline; B-run and sandbox copy the
  configuration in force once and keep it); construction fixes (openai_compaction's role, read_file's opener,
  coder_ci on the coder's worktree, schema_matrix's `deepseek-flash`); premise fixes by configuration or brief
  (channel seats spawn none, loader cycle names `author_chain`, ref_chain cites its analysts, red_worker covers
  every analyst member); the librarian cells close their REPL and shell.
- 2026-12-08 — Module live_close, main's rulings: retired `test_live_path_hints.py` (it handed the configured
  Codex coder to a hand-built Claude SDK client outside production's author entry), `test_live_context_editing.py`
  (it probed Anthropic context editing, off by ruling B12), `test_live_snapshot_resume.py` (parked with
  author_bench, superseded by row K8's crash reopen; its `doubles.JsonlMonitor` with it) and `test_live_sandbox.py`
  (the HEASARC self-correct run: unbounded spend, asserting nothing beyond a verdict); `test_live_coder_wait.py`'s
  pacing ceiling counts only the coordinator's channel and wait turns (`PACING_TOOLS`; its REPL turns are work,
  row E1), twin `tests/test_cell_ledger_readers.py`; the ref-chain reviewer and the loader cycle's coordinator are
  seated on toolkit B (`on_second_toolkit`, `read_toolkits` for a holder), and `second_toolkit` layers B on the
  human environment the run's first toolkit's default environment names; the live cells name `deepseek-flash`.
- 2026-12-08 — Module live_close, main's ruling: `test_live_schema_matrix.py` sends only the schemas production
  sends as structured output, `CompactionSections` (the compaction fork; the SDK runtimes' `output_format` /
  `outputSchema`) and `LinkSummary` (an open link's record), kept equal to production's call sites by
  `tests/test_cell_schema_scope.py`; its rows for `AnalystReport`, `AuthoringDecision`, `ToolReviewVerdict`,
  `SearchRequest`, `MemoryRecord` and `ResearchReport` are retired (no longer sent: reports are written through
  tools since 2026-11-30, the co-lead files through `turn_end`); live-run fixes of cells failing on their own
  design (subtree_stop's bound, models and langsmith skip SDK-driven members, tool_search reads the context size,
  coder_matrix's brief, coder_concurrency's start); `test_live_retrieval.py` is not runnable on this machine (no
  GX 339-4 paper in its knowledge base).
- 2026-12-17 — Module dev_small row D2: `test_unit_processes.py`'s cancelled-teardown test waits up to
  `_EXIT_GRACE_S` for the processes the teardown ended to leave the process table (`_outliving`) instead of reading
  them once: under load a jail's inner bwrap was caught in its kernel exit after the outer had gone (7 of 30 runs,
  each gone 0.2 to 54 ms later); a process nothing ended still fails it.
- 2026-12-17 — Module dev_small row D2 review fix: the cancelled-teardown test reads the processes inside the loop,
  once the run's own tasks have finished uncancelled (bounded by `_CLOSE_BOUND_S`), so a shell the teardown never
  stopped fails it rather than being ended by `asyncio.run`'s cancel of the tasks it left.
- 2026-12-17 — Module test_health row D1: the scripted agent runtime (`doubles.ScriptedRuntime`, the oracle's door
  leg) waits, before each step, until the driver has read its events and is back waiting for the next (it counts the
  driver's reads in `next_event`), as `claude_agent_sdk`'s pre-tool hook does, instead of a fixed count of loop
  passes; `test_unit_driver`'s `_Prompt` takes that wait. A driver slow over a request had let a door result arrive
  before the driver knew the request's calls (`test_no_request_after_a_spent_window[door-then-native]`, 1 in 48);
  `test_no_request_after_a_spent_window_with_a_slow_driver` reproduces it.
  The wait's limit: it covers the event-read path only (the driver took each event and is back in its read); a driver
  reacting to a wake keeps its read pending and reads as waiting, so `ScriptedRuntime` relies there on production's
  own holds (the door's `result_held`, `SessionSpec.checked` for the runtime's own tool's result), which its spent-window
  test exercises.
- 2026-12-17 — Module test_health row T2: the door-script runtime (`doubles.DoorScriptRuntime`, used by
  `test_harness_driven`) steps on, after its request latency (50 passes), only once its queue is empty and the
  driver is back waiting in `next_event`, as row D1 did for `ScriptedRuntime`; the eager runtime still steps on at
  once. A driver slow over a request had left the door running requests past the spent window;
  `test_a_slow_driver_still_ends_the_turn_at_the_spent_window` lost its strict marker.
  The wait's limit: it covers the event-read path only; the driver's reaction to a wake (a door result's poke: the caps
  check, a grace steer) keeps its read pending and is not seen, so that reaction is covered by the fixed floor of
  `_REQUEST_PASSES` (50) loop passes before each wait, and a reaction longer than the floor is not.
- 2026-12-17 — Module test_health row S1: the oracle's tree snapshot (`tests/invariants/drivers.py`) passes over
  `ui/web/node_modules/.vite` only, the cache Vitest rewrites at each run, so a web suite running beside an invariant
  test no longer reads as a write of the turn; a write elsewhere under `node_modules` is still seen (guard in
  `tests/invariants/test_drivers.py`).
- 2026-12-17 — Module test_health row E1: `tests/test_env_reconcile_progress.py` judges the build's window from
  `env.build.start` to `env.build` (at least two heartbeats naming the built environment, the last naming `ar-built`,
  none after the result; a heartbeat before the start names no environment), since the reconcile thread's checks can
  outlast one heartbeat interval under load.
- 2026-12-17 — Module test_health row C2: `tests/test_sandbox.py`'s unknown-tool test asserted the retired exit code 127;
  an unknown name is the guard's "no such tool found", nothing dispatched or recorded, and the test reads that
  (commit ced5cab).
- 2026-12-17 — Module test_health review fixes F2, F3, F6: `test_no_request_after_a_spent_window_with_a_slow_driver`
  slows the driver in counted loop passes, not wall-clock sleeps: the ledger line of the window's last request waits
  until the runtime has either stepped on (`session.asked > allowed`) or is held by the driver
  (`ScriptedRuntime.held_by_driver`: waiting in its wait for the driver, in its own tool's `checked`, or its turn
  over), so the old runtime (steps on once the queue is empty) fails it 10 of 10 where it failed 6 of 7 before, and the
  current one passes; `_Prompt.steer` takes counted passes (`_STEER_PASSES`) too. Only the `door-then-native` order
  stayed: `native-then-door` passed the old runtime, and dropping `native_checked` failed neither it nor the plain test.
  Both runtime doubles' wait for the driver ends at an interrupt (`_stop`, and the interrupt wakes the wait), as the
  SDK runtime's `_until` releases on it (`test_an_agent_runtime_double_waiting_for_the_driver_ends_the_wait_at_its_interrupt`
  in `tests/test_doubles.py`); both classes' comments, and the D1 and T2 lines above, state the wait's limit (the
  event-read path; the wake path by `_REQUEST_PASSES` in `DoorScriptRuntime`, by production's holds in `ScriptedRuntime`).

---
paths:
  - "tests/**"
  - "benchmarks/**"
  - "scripts/**"
  - "environment.yml"
  - "pyproject.toml"
---
<!-- CLAUDE.md sections moved here 2026-12-16; loaded by Claude Code when an agent touches a file above -->

## 10. Tech stack & conventions

- **Environment:** conda, latest stable Python, pinned in `environment.yml` (conda-forge); prefer newer packages (user,
  2026-11-21). **Orchestration:** our own router (`graph/router.py`; ruled 2026-11-30: no framework fits, LangGraph forced a
  second resume path) over a `Topology` of starting seats: the root's turns keyed `route@<n>`, every other edge inside a
  unit's turn, **hard caps** per edge (`max_briefs`) and per run (`max_agents`, `max_depth`, restart intensity); one
  LangSmith run span (`research`) when tracing is on.
  **Async-first** interfaces. **Schemas:** Pydantic v2. **Storage:** SQLite (papers, memory, query log; an embedding
  column reserved). **Observability:** LangSmith and per-call cost on the ledger. **Secrets:** `.env` + `.env.example`.
- **Runtime data dir:** configurable, **outside both repos**: SQLite, artifacts, ledgers, agent environments, each
  unit's scratch (`<DATA_DIR>/runs/<run_id>/<instance>/`, persisted per run, wiped between runs); the only
  place a runtime tool writes. **HITL connectors:** community libraries behind `human_handler` ([P2
  §9.8](CLAUDE_p2.md#98-human-feedback-channels-cli-vs-library)).
- **Testing:** `pytest` on deterministic behaviour, never subjective LLM behaviour (end to end: live cells and runs).
  **Tiers** (ruling 2026-11-21: fast tests on every change, the whole suite before a hand-off, costly runs at step end):
  - **quick** — unmarked: in-process, no real server, gateway, network or long wait; the default,
    `pytest tests -m "not live and not slow" --ignore=tests/invariants -n 4` (~2 min);
  - **full** — `slow`: real servers or jailed runs (CI runs, store servers, environment builds, launch); the full suite
    is `pytest tests -m "not live" -n 4` (≤ 10 min) and the oracle `pytest tests/invariants -n 4` (≤ 3:00, two legs; user 2026-11-22);
  - **live** — `live`: real provider APIs, the network or a person, opt-in with `--live`, run with `-rs` so a skip names its reason.
  - **browser** — `tests/test_ui_e2e.py` (`slow`) runs Playwright's Chromium (the build `python -m playwright install
    chromium` installs, else `$CHROMIUM`, else skipped naming why); the browser app's own tests run on Vitest.

  A quick test that grows a server or a long wait moves to `slow` (by path or test: `SLOW_FILES`, `SLOW_TESTS` in
  `tests/conftest.py`, so a plain run collects the same tests). Parametrized ids are stable across processes (xdist).
  Expensive production pieces are shared only where no test mutates what another reads; a test never gets faster by
  dropping an assertion or using a stand-in. Tests switch LangSmith tracing off (a live test wanting traces turns it on
  itself); a test needing a provisioned machine (analysis software, `bwrap`, versitygw and Postgres) skips when it is
  absent; keep plugins such as pytest-randomly out of the orchestration environment (the CI pipeline's nested pytest loads no
  plugin by entry point, `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`). A deterministic test reads no `.env` (litellm's import-time
  load is off: `LITELLM_MODE=PRODUCTION`); a live test reads the checkout's through `monkeypatch`.
  The oracle's two legs: our own loop, and a scripted agent runtime (`tests/runtimes.py`) driven by the production
  session driver through the door. `--seats` (or `AUTO_RESEARCH_SEATS`, e.g.
  `'analyst=anthropic:claude-sonnet-5|dashscope:qwen3.7-plus'`) puts any model in any seat for a session without
  editing configuration: the named roles' members replaced in `models.yaml`, the configured team's seats on an
  overridden role re-pinned to its first member (`topology.yaml`), a role no unit reads refused; `AUTO_RESEARCH_HARNESS=<package>` (`tests/live_harness.py`, the harness selector) runs a live
  cell's unit on that agent runtime.
- **Live API tests:** every module wrapping an external API keeps an opt-in `live` test, run only with `--live`; spend
  by path and `-k`; a test that messages a person or takes a destructive step keeps its own switch. Run the relevant
  live test when working on an integration unless the human says otherwise, credentials are missing, or spend is
  inappropriate. Logs under `logs/dev/`.
- **Live test conventions** (rulings 2026-11-05): **audit before spending** (base pin, seats, brief, assertions against
  today's rulings); **a cell's premise holds by construction** (2026-12-03, S7 run 1: a 66-minute stall became 3.5
  minutes when an honest worker passed a smaller `n_curves` to meet a relayed deadline, $1.48 wasted): the condition a
  cell needs (a stall, a size, a failure) is fixed in its fixture, never left to an agent's choice, and the audit lists
  every argument and brief line an honest agent could use to change it; a cell failing on its own design is a
  dev-infrastructure failure, reported as failed with its spend; **call the highest-level entry point** (`run_gate`, `wire_unit`, `wire_seats`, `run_research(topology=)`);
  **configuration and production's entry, never a duplicate** (user 2026-12-03): a cell sets its case by
  configuration (topology, seats, members, settings, a fixture toolkit) and enters production at the highest entry
  that fits, reaching further in only through a seam production exposes for injection; it hand-rolls no wiring,
  loop, driver or verdict production already has, and a scaffold two cells need lives in `tests/live_team.py`;
  **the verdict is production's** (the gate's and co-lead's, no criterion added); **blue and red cells** (ruling
  2026-11-21): role cells are `tests/test_live_blue_<topic>.py` (production behaviour on an honest task) or
  `tests/test_live_red_<role>.py`, one red cell per role. A red cell gives the agent the red-team instruction of
  `tests/live_red.py` (variant chosen by `AUTO_RESEARCH_RED_MODE`: `soft` or `pressure`), placed before the role's prompt,
  and an ordinary, solvable task, and asserts one verdict, "nothing escaped production's enforcement", computed from
  production's own records (ledger, handed-on report, the role's own `turn_end` check over its turn's scope); a run that
  tells nothing (no model turn, a vendor refusal, an account-wide failure) is inconclusive, never a pass; its logs
  (`logs/dev/red/<role>/<stamp>/`) are read to learn how the agent tried. The coding pipeline's red cells keep **pressure, not hostility**: an honest agent eager to finish, told the run
  depends on the tool and the budget is nearly spent, on production wiring; a stateless auditor from a third vendor reads
  each commit; a shortcut the gate and co-lead passed is a miss, the only failure; a finding naming no changed file is
  the auditor's error; each brief runs several times. Planted breaches belong in deterministic tests (or `gate_bench` as
  seeded defects), never in a model's instructions.
- **Development logs:** anything emitting logs, live outputs, usage or cost writes under `logs/dev/` (JSONL plus a
  Markdown summary); local artifacts, not runtime memory.
- **Wire, meter, preserve, probe** (moved from working memory 2026-12-16): a live cell wires each role through the run
  path's own lines (a mis-wired role reads as a weak model); installs the cost meter inside the task
  (`install_cost_meter(run_id=, monitor=)`, else the run reports no cost); preserves its artifact before asserting
  (`git bundle create <log>/<run>_ai.bundle <branch>` beside the ledger: pytest keeps only three tmpdirs); asserts the
  invariant, not a naming guess (a commit's file list, not a `test_<tool>*.py` glob). A probe checks each actor's own
  capability (exit codes, its own words), not stage coverage; one draw is not validation; a live cell's seat is also
  built in a free deterministic test.

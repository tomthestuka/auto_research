# scripts/ — development tools

## Purpose

Tools a person or a coding agent runs by hand while building and watching `auto_research`. None is part of the
runtime, none is imported by `src/` or by any test under `tests/` (a quick guard test refuses an import outside
production code), and none is tested by the suite. Each writes only under `logs/dev/` or the file it is given.

## Scripts

| Script | What it does |
|---|---|
| `run_monitor.py` | Tails a live run's `monitor.jsonl` and prints one line per significant event (level ≤ 4 and `human.query`) plus a heartbeat; stops on `run.finish`/`run.error`. Meant for the harness `Monitor` tool. |
| `trial_heartbeat.py` | Appends a mechanical heartbeat (phase, counts, cost, cap proximity, errors) for one live run to a notes file, with `ALERT:` lines as the wake signal; no model call. Its first argument is the run's record folder (`<runtime>/ledgers/<run_id>`), holding the ledger and the run's lock; whether the backend lives is the lock's answer (`run_lock.held_at`), so a quiet ledger is a plain line with how long it has been quiet, and the alert is a free lock with no `run.end` as the ledger's last line (it keeps beating after that alert, so a resume is watched; it ends at `run.end` with the lock free, or at `run.finish`). Reads the run's ledger as the topology launch writes it (spawns, `spawn.task` briefs per child, `spawn.report` deliveries, `unit.turn.end` outcomes, the root's `route.*` lines, `pipeline.link.open` author links) and the caps `tool_author_cap`, `tool_author_submit_cap` and `max_briefs` from the configuration it runs under. |
| `check_qwen_entitlement.py` | Asks whether the configured DashScope key can make an inference call yet (CLAUDE.md §13 "Coder seats"); prints the answer, never the key. |
| `compaction_replay.py` | Replays the compactor (`harness.context.compact`) over recorded run ledgers at chosen points, each ledger read bounded at its point; `--live CAP` makes paid fork calls only on the user's go. Its `LEDGERS` constant names the ledger folder (repoint it when the old ledgers arrive). |
| `compaction_audit.py` | A block-level account of every replay point through the compactor's accounting seam (`harness.context.Seams`); reads `compaction_replay.py`'s points. |
| `smoke_structured_output.py` | A paid one-off smoke (`AUTO_RESEARCH_LIVE_STRUCTURED_SMOKE=1`): one native structured-output call and one forced function call per provider of the configured reviewer members, logged under `logs/dev/structured-output/`; reads the checkout's `.env` when run. Moved from `tests/` (never collected there, row S). |
| `experiment_topology.py` | The topology experiment's harness (plan row E4; arms as topologies, step 6a row X): arms F (the configured default topology, the reviewer's and librarian's `grant.spawn` emptied and `max_depth` 1, so only the coordinator spawns analysts), R (`reviewer_only()`, the reviewer holding `author_tools: [research_toolkit]` as a seat edit) and RC (R + the overseer; since row ON every run holds it, so R and RC coincide), each launched with `run_research(topology=)` on the same task and context line (`ask` and `message` in every arm, user ruling 2026-11-30) in a child process each, unattended (`human_channel="none"`); every trial on a fresh state in a neutral folder (its own config copy, runtime dir with its environments, papers dir, local store, toolkit clone at one base commit) and on the code `init` recorded; a stop past the limit inside the run's process by SIGTERM (production's signal handler, the interrupt `/stop` uses); scoring by `python -m auto_research.monitor metrics`; `summary.md`; a blind export of the final reports, shuffled, with the key apart; a dry mode capturing the first requests through a local fake provider network (no paid call); a leak audit of what agents can read (the brief and the context line exempt); `self-check` for its own logic (the stop, the blinding, the needles, and each arm's topology passing the launch's seat checks on the configuration in force). |
| `measure_unit_memory.py` | Memory per unit (module unit_repl, row M0): N `analyst` seats (the template, `reach.stores` edited to `{}`: no keys, no store) seeded and wired through production (`wire_seat_files`, `wire_unit`) on a throwaway run under a copy of `config/` (the configured runtime dir for its built environments; the run folder, ledger and toolkit views removed after); each unit's shell server and default REPL started as its first turn starts them (`Unit._start_processes`), its opener at a first read; one `ar-xspec` pool REPL (routed by `PersistentSandbox.call_tool`, importing `xspec_utils.skills`), one claude-agent-sdk CLI and one openai-codex app-server through their adapters' `start()`, no model request sent; psutil PSS, USS and RSS per process, summed per jailed tree and grouped by kind; starts stop under `--floor-gib` of available memory; `measure.jsonl` and `summary.md` (per-kind table, per-unit totals, the orchestrator's one-time and per-unit growth, 20-unit projections on our loop and on each SDK, with and without an xspec pool per unit, against total RAM and a 60% budget). |
| `report_look.py` | Screenshots of `report.html` for its look (module report_polish): without `--page`, a fixture report rendered through production (a worker's loop over three chained toolkit calls on `tests/doubles.py`'s fake tool process and store records, a paper, the reviewer's `turn_end` render), else the page given; Playwright's Chromium shoots full pages at 1440 and 1024 wide in light and dark, a value's popover opened from the keyboard and the full chain behind it, the popover at 390 wide, and a print PDF, under `logs/dev/report-look/<stamp>/` or `--out`; `--report` renders a run's filed root report (`<ledger>/reports/<root>/review<n>.jsonl`) again through today's renderer over that run's receipts and ledger and shoots it; `--value` opens the box its `aria-label` names; every set adds the README's shots (light, 1100 wide, scale 2: the page's top through the key findings, the value's popover down to its second store object, each figure). |
| `agent_gate` | The coder's stop gate (bound by the `dev-conventions` plugin's SubagentStop hook, run in the coder's checkout): the quick tier (`-m "not live and not slow"`, `-n 2`, `PYTHONPATH=<checkout>/src`) of every test file changed since the branch left `main`; a strict xfail that now passes counts as passing (a row's code works before its marker comes off; read from pytest's `--junitxml` failure message `[XPASS(strict)]`, not from the short summary, whose reason pytest drops from a long line), every other failure or error, or a pytest that does not run, fails it (exit 1) with its lines printed; exit 3 is advisory, shown to the coder once: strict xfails still unbuilt (some may be other rows'), or source changed with no test file changed. Python from `AGENT_GATE_PYTHON`, else `~/miniconda3/envs/auto_research/bin/python`. |
| `ui_look.py` | Screenshots of the agent map's main states (sign-in, the new-run page with a seat open, its More fields and the palette; a run working, its inspector's Activity, a tool call, Brief, Details, a steer; a question waiting for you, the run's palette, a report awaiting reply, finished with its Report menu; stopped, resumed), light and dark at 1440 and 1024 wide, on production's UI server and detached runs with scripted models (the browser tests' scaffold `tests/ui_e2e.py`, scenarios `ui_watch` and `ui_hold`); a step the shot UI lacks is skipped and noted in `notes.md`, so an older checkout can be shot too (module ui_attention, main's ruling 6); `--run RUN_ID` shoots a run of the configured runtime instead (production's UI app alone, a `--size` window, default 1440x900, scale 2, light and dark): the whole team fitted with no panel (`--team`), `--agent`'s panel open, and link `--link`'s panel at its tab `--tab` (default Review); `--below-header` leaves the run's header, which shows its question, out of the shots. |

## How to run

From the repository root, in the `auto_research` conda environment:

```
python3 scripts/run_monitor.py [logdir] [level_max] [heartbeat_s] [--attach-newest] [--from-end]
python3 scripts/trial_heartbeat.py <ledger_dir> <notes_file> [interval_s]
python scripts/check_qwen_entitlement.py
python scripts/compaction_replay.py [--preview DIR | --plan | --live CAP]
python scripts/compaction_audit.py [--slices]
AUTO_RESEARCH_LIVE_STRUCTURED_SMOKE=1 python scripts/smoke_structured_output.py
python scripts/experiment_topology.py init|dry|run|invalidate|score|blind|leak-check|self-check [...]
PYTHONPATH=<checkout>/src:<checkout> python scripts/report_look.py [--page <report.html> | --report <review.jsonl>] [--value LABEL] [--out DIR]
PYTHONPATH=<checkout>/src:<checkout> python scripts/ui_look.py <label> [--run RUN_ID [--team] [--agent NAME] [--link N [--tab TAB]] [--size WxH] [--below-header]] [--out DIR]
PYTHONPATH=<checkout>/src python scripts/measure_unit_memory.py --units N [--floor-gib 3] [--sdk claude,codex] [--out DIR]
```

`measure_unit_memory.py` starts jailed processes: take the master plan's "Suite running" line first, run N=3,
then a larger N only while available memory stays well above the floor.

Each script's docstring holds its full usage and outputs.

## Changelog

- 2026-11-30 — Folder created (user ruling A/B: tests depend on production code only; the dev tools still in use
  move from the untracked `tmp_scripts/` into this tracked folder). Moved: `run_monitor.py`, `trial_heartbeat.py`,
  `check_qwen_entitlement.py`, `compaction_replay.py`, `compaction_audit.py`; `snapshot_pytest.sh` (an old host's
  paths) dropped.
- 2026-11-30 — `experiment_topology.py` added (row E4). Main's rulings: one child process per run, stopped by
  SIGTERM through production's signal handler (no command context reaches a headless `run_research`), recorded
  `by: signal`; per-trial config copy under `AUTO_RESEARCH_CONFIG_DIR`, never the tracked `config/`; the two
  absent `test_data` sets pointed at empty folders; fresh runtime dir, papers dir, store and toolkit clone per
  trial (every trial from the same empty state; built environments too, production refusing a linked conda
  folder); dry mode answers the first unit request 400 (the reviewer's), no scripted reviewer. Review fixes: the
  stop inside the run's process, code pinned per experiment, neutral folders and run ids, blind export shuffled
  apart with ids and handles tokenized, invalid trials marked, the overseer's cost counted once.
- 2026-12-01 — Step 6a row X: `experiment_topology.py`'s arms are topologies (`arm_topology`): F (only the coordinator
  spawns analysts), R (the reviewer alone holding the coding pipeline grant) and RC (R + the overseer), replacing
  F/D/DC's seat edits (`--arm` choices, `experiment.json` `arms`, the dry mode's prompts read from each arm's
  seats); the request carries the plan's context line (`CONTEXT`, exempt from the leak needles); `blind()` learns
  the run's instance names from its ledger (`run_names`: `unit.spawn`, `spawn.task`, `unit.seat`) and redacts
  them, with the configured seat names, in handles, instance paths and as words (`reviewer` and `overseer` kept
  as words); `self-check` checks the arms (`check_arms`) and the name blinding.
- 2026-12-01 — Step 6a row X review F2: `blind()` redacts a name as a bare word only when it holds an underscore or a
  digit (`identifier_like`; a plain word such as `papers` stays in prose and in the page's code, redacted in
  handles and instance paths), the others listed per report in the key (`names_left_as_words`) for a person to check.
- 2026-12-01 — Row 6a D2: `trial_heartbeat.py` reads the current ledger and configuration: the retired `debate_max_rounds`, `max_iterations`, `review_submits`, lead cycles, reviewer verdicts, worker statuses and `analyst_worker.analyze.no_report` replaced by `max_briefs` (most briefs to one child), `tool_author_submit_cap`, author links (`pipeline.link.open`), child reports (`spawn.report`), unfiled turns (`unit.turn.end`) and the root's turns (`route.turn`); `coder.tool_use` for the coder's calls; the phase read from the router's and the spawns' lines; caps read from `orchestration.yaml` (defaults when it names none).
- 2026-12-01 — Row 6a D2 review F6: `trial_heartbeat.py`'s phase is the one of the marker event that fired last (`finished` once `run.finish` fired); a configured cap of 0 is read as 0.
- 2026-12-03 — Row S: `smoke_structured_output.py` moved here from `tests/dev_smoke_structured_output.py` (a dev tool pytest never collected; its `.env` read stays inside `main`).
- 2026-12-04 — Row M0 (module unit_repl): `measure_unit_memory.py` added. It runs against the configured runtime dir
  (a fresh one would need every environment built; production refuses a linked conda folder) under a throwaway run
  id whose run folder, ledger and toolkit views it removes; a worktree holds no `.env`, so no key reaches the SDK
  processes and no model request can be sent. Its outputs under `logs/dev/` are gitignored.
- 2026-12-05 — Row ON: `experiment_topology.py`'s arms no longer pass `overseer=` (every run holds the overseer);
  R and RC coincide, RC kept as a name so earlier records read; `self-check` asserts the overseer's seat in every arm.
- 2026-12-07 — Row L (module ui_runtime): `trial_heartbeat.py` reads the run's end from its ledger's last line
  (`run.end`) and its lock (`run_lock.held_at`, the optional fourth argument naming the record folder); `result.json`
  retired.
- 2026-12-08 — Module report_polish (main's D11): `report_look.py` (a fixture report through production, or a given
  page; Playwright shots light and dark, popovers, a print PDF), the one script importing `tests/doubles.py`'s fakes.
- 2026-12-08 — Module ui_attention row L: `ui_look.py` (the agent map's look shots; the r4 script it replaces was never tracked).
- 2026-12-16 — `agent_gate`: the coder's stop gate for the `dev-conventions` plugin (session conventions).
- 2026-12-16 — `agent_gate` review fixes (`logs/dev/reviews/conventions_AB.md`): a pytest that does not run fails; unbuilt strict xfails and an untested source change are advisory (exit 3).
- 2026-12-16 — `agent_gate` row AG: a strict xfail that now passes is read from the junit XML, not the `FAILED` summary line (pytest drops the reason from a long line, so the gate failed a working row).
- 2026-12-17 — Module dev_small row D1 (user ruling: the run's lock is liveness's one source): `trial_heartbeat.py` alerts "BACKEND DIED" when the run's lock is free and the ledger's last line is not `run.end`, read lock first; the quiet-ledger alert is retired (a gate's pytest writes nothing for minutes on a healthy run), each beat shows whether the lock is held and how long ago the last event was written; the first argument is named `<ledger_dir>` and the fourth argument is dropped (the lock always lies beside the ledger; other argument counts are refused); review fix: the alert names the ledger line it fired at, so a resumed run that dies again alerts again.
- 2026-12-17 — README media from a real run: `report_look.py` gains `--report` (a run's filed report rendered again through today's renderer), `--value` and the README's shots; `ui_look.py` gains `--run` (a run of the configured runtime as production's UI serves it: the whole team, an agent's panel, a coding link's panel at a tab; `--size`, `--below-header`).

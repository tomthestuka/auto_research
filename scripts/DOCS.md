# scripts/ — development tools

## Purpose

Tools a person or a coding agent runs by hand while building and watching `auto_research`. None is part of the
runtime, none is imported by `src/` or by any test under `tests/` (a quick guard test refuses an import outside
production code), and none is tested by the suite. Each writes only under `logs/dev/` or the file it is given.

## Scripts

| Script | What it does |
|---|---|
| `run_monitor.py` | Tails a live run's `monitor.jsonl` and prints one line per significant event (level ≤ 4 and `human.query`) plus a heartbeat; stops on `run.finish`/`run.error`. Meant for the harness `Monitor` tool. |
| `trial_heartbeat.py` | Appends a mechanical heartbeat (phase, counts, cost, cap proximity, errors) for one live run to a notes file, with `ALERT:` lines as the wake signal; no model call. Reads the run's ledger as the topology launch writes it (spawns, `spawn.task` briefs per child, `spawn.report` deliveries, `unit.turn.end` outcomes, the root's `route.*` lines, `pipeline.link.open` author links) and the caps `tool_author_cap`, `tool_author_submit_cap` and `max_briefs` from the configuration it runs under. |
| `check_qwen_entitlement.py` | Asks whether the configured DashScope key can make an inference call yet (CLAUDE.md §13 "Coder seats"); prints the answer, never the key. |
| `compaction_replay.py` | Replays the compactor (`harness.context.compact`) over recorded run ledgers at chosen points, each ledger read bounded at its point; `--live CAP` makes paid fork calls only on the user's go. Its `LEDGERS` constant names the ledger folder (repoint it when the old ledgers arrive). |
| `compaction_audit.py` | A block-level account of every replay point through the compactor's accounting seam (`harness.context.Seams`); reads `compaction_replay.py`'s points. |
| `smoke_structured_output.py` | A paid one-off smoke (`AUTO_RESEARCH_LIVE_STRUCTURED_SMOKE=1`): one native structured-output call and one forced function call per provider of the configured reviewer members, logged under `logs/dev/structured-output/`; reads the checkout's `.env` when run. Moved from `tests/` (never collected there, row S). |
| `experiment_topology.py` | The topology experiment's harness (plan row E4; arms as topologies, step 6a row X): arms F (the configured default topology, the reviewer's and librarian's `grant.spawn` emptied and `max_depth` 1, so only the coordinator spawns analysts), R (`reviewer_only()`, the reviewer holding `author_tools: [research_toolkit]` as a seat edit) and RC (R + `overseer=True`), each launched with `run_research(topology=)` on the same task and context line (`ask` and `message` in every arm, user ruling 2026-11-30) in a child process each, unattended (`human_channel="none"`); every trial on a fresh state in a neutral folder (its own config copy, runtime dir with its environments, papers dir, local store, toolkit clone at one base commit) and on the code `init` recorded; a stop past the limit inside the run's process by SIGTERM (production's signal handler, the interrupt `/stop` uses); scoring by `python -m auto_research.monitor metrics`; `summary.md`; a blind export of the final reports, shuffled, with the key apart; a dry mode capturing the first requests through a local fake provider network (no paid call); a leak audit of what agents can read (the brief and the context line exempt); `self-check` for its own logic (the stop, the blinding, the needles, and each arm's topology passing the launch's seat checks on the configuration in force). |

## How to run

From the repository root, in the `auto_research` conda environment:

```
python3 scripts/run_monitor.py [logdir] [level_max] [heartbeat_s] [--attach-newest] [--from-end]
python3 scripts/trial_heartbeat.py <run_dir> <notes_file> [interval_s] [<ledger_dir>]
python scripts/check_qwen_entitlement.py
python scripts/compaction_replay.py [--preview DIR | --plan | --live CAP]
python scripts/compaction_audit.py [--slices]
AUTO_RESEARCH_LIVE_STRUCTURED_SMOKE=1 python scripts/smoke_structured_output.py
python scripts/experiment_topology.py init|dry|run|invalidate|score|blind|leak-check|self-check [...]
```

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

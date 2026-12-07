# `auto_research.cli` — CLI entry point

## Purpose
Lets a human run a full research request without writing Python:
`python -m auto_research "your question here"`.

## Architecture
A `__main__.py` delegates to `cli.main`. The CLI parses args and calls
`auto_research.graph.run_research()` (which owns the now-async launch preflight: `.env` +
keys, author↔reviewer decorrelation, and the human-channel ping), writes the full monitor
JSONL plus a
grouped Markdown report, streams compact monitor progress lines to stderr during
the run, and prints the root's last report (whether it was accepted, and its rationale or its summary).

## Interfaces / Contracts
- Command: `python -m auto_research "your question here"`.
- Positional `request`: research question.
- `--context TEXT`: optional request context.
- `--constraint TEXT`: optional repeatable request constraint.
- `--chatter N`: monitor verbosity from 1 to 10. Controls live stderr summaries
  and the grouped Markdown report; the JSONL log remains full fidelity.
- `--monitor-jsonl PATH`: optional JSONL output path. Defaults to a timestamped
  file under the runtime data dir.
- `--monitor-md PATH`: optional grouped Markdown report path. Defaults beside
  the JSONL file.
- `--format text|json`: print human text or a JSON object with verdict and
  monitor paths. Live progress uses stderr so JSON stdout stays machine-readable.
- `--topology FILE`: the run's team (a YAML or JSON `schemas.topology.Topology`), passed as
  `run_research(topology=…)`; default the default topology (the reviewer, the librarian and the
  coordinating analyst). A resume runs the topology its launch recorded: it may name that one
  (identical by canonical hash) and is refused another (`graph.router.launch_mismatch`).
- `--run-id ID`, `--resume`: pin the run's id (its ledger and `result.json` beside it); resume that run
  from its ledger (the question optional: a resume runs on the one its launch recorded). The terminal
  marker `result.json`: `done`, `interrupted` (exit 130), `failed` (a crash, re-raised); a refused
  resume (`graph.runtime.ResumeRefused`: the run's process still alive, an old-format ledger, a
  finished run, a launch mismatch) writes none: a finished run stays `done`, a live run keeps going (R2h).
- `--human {auto,cli,none,slack,telegram,ui,whatsapp}` (default `auto`): the raise-to-human channel a
  blocked agent uses, passed as `run_research(human_channel=…)`. `auto` picks the terminal
  (stdin) when interactive, else the configured connector; `ui` takes answers from the agent map
  only; `none` runs headless.

## Dependencies
- External: `python-dotenv`.
- Internal: `auto_research.graph`, `auto_research.monitor`,
  `auto_research.schemas`.

## Dictionary-level reference
- `build_parser() -> argparse.ArgumentParser` — constructs the command-line
  parser.
- `main(argv=None) -> int` — CLI entry. Parses args (incl. `--human`), runs one monitored
  request via `run_research(human_channel=args.human)` — which owns the async launch preflight
  (env + decorrelation + channel ping; crashes with a clear aggregated message on any failure)
  — with live stderr progress, writes monitor artifacts, and prints the end-of-run summary block
  (`ResearchRun.summary()`: cost, wall clock, tools authored, report paths) followed by the final
  verdict fields.
- `_result_path(run_id) -> Path` — the terminal `result.json`, beside the run's ledger; `_write_result`.
- `auto_research.__main__` — module entry point for `python -m auto_research`.

## Changelog
- 2026-05-26 -> 2026-06-15 — CLI built: chatter, JSON/text output, monitor paths, report formats,
  `.env` + `check_required_env()`; streaming `RunMonitor`; preflight owned by `run_research`;
  `--human {auto,cli,none,slack,whatsapp}`.
- 2026-07-29 -> 2026-07-31 — `--format text` leads with `ResearchRun.summary()`. Ctrl-C/SIGTERM
  route through `RunControl.interrupt` (`install_signal_handlers=True`); `UserInterruptionError`
  writes `result.json` status `interrupted` and exits 130.
- 2026-09-25 — [R1] Text output prints `Assigned to:` in place of the two removed verdict flags.
- 2026-11-23 — R2h (step 5) and its review: a refused resume (`ResumeRefused`) writes no
  `result.json` at all. First it kept an existing one (a finished run's `done` had been overwritten
  with `failed`, which made the detached client read it as failed); the review found a run still
  running had none.
- 2026-11-30 — `_write_result` adds `metrics` to every `result.json`: the last `run.metrics` the run's
  ledger holds (`monitor.metrics.recorded_metrics`), `None` when none was recorded.
- 2026-11-30 — Run metrics review: `_write_result(run_id, payload, *, ledger=None)` reads `run.metrics`
  from the CLI's own ledger path (`--monitor-jsonl` included); a read that fails is recorded as
  `metrics: {"error": ...}` and the marker is still written.
- 2026-11-30 — `--overseer`: launch the run with the overseer (`run_research(overseer=True)`).
- 2026-11-30 — `--overseer` help: the overseer reviews each spawn (an ask is not reviewed).
- 2026-12-01 — Step 6a row S: `--topology FILE` (a YAML/JSON topology) replaces `--max-iterations`; a resume names neither.
- 2026-12-01 — Docs: the CLI prints the root's last report (review S1 10); a run launched with no `--topology` runs `config/topology.yaml`.
- 2026-12-01 — Row S review S3: `--topology` help names the configuration's `topology.yaml`; a resume may name its recorded topology (identical by canonical hash) and is refused another.
- 2026-12-01 — Row 6a D (docs): the body agrees with the S3 review line (a resume may name its recorded topology).
- 2026-12-05 — Row ON (user ruling): `--overseer` removed; every run holds the overseer, which reviews each spawn.
- 2026-12-07 — Row C (module ui_runtime): `--check FILE.json` ({request, topology, channel}) prints the launch's no-model
  checks as `[{path, message}]` (a JSON pointer into the file; `graph.runtime.check_launch`), exit 0 when none, 1
  otherwise; runs nothing and writes nothing (main's rulings Q2, Q3).
- 2026-12-07 — Row H (module ui_runtime): `--human ui` (answers from the agent map only).

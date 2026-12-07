"""Command-line interface for monitored research runs."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
from typing import Sequence

from auto_research.graph import run_research
from auto_research.graph.detached import jsonable
from auto_research.graph.runtime import ResumeRefused
from auto_research.monitor import RunMonitor, default_monitor_jsonl_path, validate_chatter
from auto_research.run_control import UserInterruptionError
from auto_research.sandbox.workspace import resolve_record, run_dir
from auto_research.schemas import ResearchRequest


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser."""

    parser = argparse.ArgumentParser(prog="python -m auto_research")
    parser.add_argument("request", nargs="?", default=None,
                        help="Research question to run through the graph (a --resume takes the run's own).")
    parser.add_argument("--context", help="Optional context for the research request.")
    parser.add_argument(
        "--constraint",
        action="append",
        default=[],
        help="Optional request constraint. May be supplied more than once.",
    )
    parser.add_argument(
        "--chatter",
        type=int,
        default=10,
        help="Monitor verbosity from 1 to 10. Higher values record more detail.",
    )
    parser.add_argument(
        "--monitor-jsonl",
        type=Path,
        help="Path for the monitor JSONL log. Defaults to the runtime data dir.",
    )
    parser.add_argument(
        "--monitor-md",
        type=Path,
        help="Path for the grouped Markdown monitor report. Defaults beside the JSONL log.",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format for the final verdict.",
    )
    parser.add_argument(
        "--human",
        choices=("auto", "cli", "none", "slack", "telegram", "ui", "whatsapp"),
        default="auto",
        help=(
            "Channel a blocked agent uses to reach you. 'auto' (default) picks the terminal "
            "(stdin) when interactive, else the configured connector. 'ui' takes answers from the "
            "agent map only. 'none' runs headless."
        ),
    )
    parser.add_argument(
        "--report-format",
        action="append",
        choices=("jsonl", "tex", "html"),
        default=None,
        dest="report_formats",
        metavar="{jsonl,tex,html}",
        help=(
            "Which report artifact(s) to produce on an accepted verdict. "
            "May be supplied more than once. Defaults to the configured report_formats."
        ),
    )
    parser.add_argument(
        "--topology",
        default=None,
        help=("The run's team: a topology file (YAML or JSON, schemas.topology.Topology). Defaults to "
              "the configuration's topology.yaml (the reviewer, the librarian and the coordinating analyst)."),
    )
    parser.add_argument(
        "--run-id",
        help=(
            "Pin the run_id so the workspace/report/JSONL land in a known, reconnectable dir "
            "and a terminal result.json is written. Used by the detached run_research_nohup "
            "backend; defaults to an auto-generated id."
        ),
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help=(
            "Resume a prior run of this --run-id from its ledger (the turn it stopped in goes on; "
            "each finished turn returns from its record) on the request, topology and "
            "--report-format its ledger recorded; a value given that differs is refused. Requires a "
            "pinned --run-id."
        ),
    )
    parser.add_argument(
        "--check",
        type=Path,
        metavar="FILE.json",
        help=("Run the launch's model-free checks on a file holding {request, topology, channel} and print "
              "[{path, message}] (a JSON pointer into the file's object); exit 0 when none, 1 otherwise. "
              "Runs nothing and writes nothing."),
    )
    return parser


def _check(path: Path) -> int:
    """``--check``: the launch's no-model checks of ``path`` (``graph.runtime.check_launch``) as JSON on stdout."""
    from auto_research.graph.runtime import check_launch

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        found = [{"path": "", "message": f"{path}: cannot be read as JSON ({exc})"}]
    else:
        found = asyncio.run(check_launch(payload))
    print(json.dumps(found))
    return 1 if found else 0


def _result_path(run_id: str) -> Path:
    """The detached run's terminal ``result.json``, beside its ledger."""
    from auto_research.sandbox.workspace import record_beside

    return record_beside(run_dir(run_id), "result.json")


def _write_result(run_id: str, payload: dict, *, ledger: Path | None = None) -> None:
    """Write the detached run's terminal ``result.json`` (the marker run_research_nohup
    tails for). ``run_id`` is auto/path-safe by the time it reaches here. ``ledger``: the run's
    ``monitor.jsonl`` (default: beside the marker), whose last ``run.metrics`` the marker carries."""
    # Beside the ledger: the run folder is writable to the jailed shell (F22 review, 2026-10-06).
    from auto_research.monitor.metrics import recorded_metrics

    target = _result_path(run_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    # The run's counters as its ledger recorded them at the end (``run.metrics``; None: none recorded).
    # A read that fails costs the counters, never the marker the detached client waits for.
    try:
        metrics = recorded_metrics(ledger or target.parent / "monitor.jsonl")
    except Exception as exc:  # noqa: BLE001
        metrics = {"error": f"the ledger's run.metrics could not be read: {exc!r}"}
    payload = {**payload, "metrics": metrics}
    target.write_text(json.dumps(payload, default=jsonable), encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    """Run one research request from the command line."""

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.check is not None:
        return _check(args.check)
    try:
        chatter = validate_chatter(args.chatter)
    except ValueError as exc:
        parser.error(str(exc))

    # A pinned --run-id (the detached backend) puts the JSONL in the reconnectable run dir.
    if args.monitor_jsonl:
        jsonl_path = args.monitor_jsonl
    elif args.run_id:
        jsonl_path = resolve_record(args.run_id, "monitor.jsonl")
    else:
        jsonl_path = default_monitor_jsonl_path("cli_run")
    md_path = args.monitor_md or jsonl_path.with_suffix(".md")
    if args.request is None and not args.resume:
        parser.error("a research question is required (a --resume takes the run's own)")
    monitor = RunMonitor(chatter=chatter, jsonl_path=jsonl_path, stream=sys.stderr)
    # A resume given no question runs on the one its ledger recorded (run_research reads it).
    request = None if args.request is None else ResearchRequest(
        question=args.request,
        context=args.context,
        constraints=args.constraint,
    )

    try:
        run = asyncio.run(
            run_research(
                request,
                monitor=monitor,
                report_formats=args.report_formats,
                human_channel=args.human,
                topology=args.topology,
                run_id=args.run_id,
                resume=args.resume,
                # The CLI and the detached backend own their process, so Ctrl-C / SIGTERM route
                # to the same interrupt `/stop` uses. A library caller never gets this.
                install_signal_handlers=True,
            )
        )
    except UserInterruptionError as exc:
        # A human stopped it. Not a crash: mark the run interrupted so a detached client reports
        # it as such, and exit non-zero without a traceback (nothing failed; someone said stop).
        if args.run_id:
            _write_result(args.run_id, {"status": "interrupted", "error": str(exc)}, ledger=jsonl_path)
        print(str(exc), file=sys.stderr)
        return 130  # conventional shell status for terminated-by-Ctrl-C
    except ResumeRefused:
        # A refused resume touched nothing of the run (step 5 R2h), its terminal marker included: a
        # finished run stays `done`, and a run still running keeps going with none.
        raise
    except Exception as exc:  # noqa: BLE001 — record an honest terminal marker, then re-raise
        # A caught crash → a `failed` result.json so the detached client raises RunDied with
        # the reason (a hard kill writes nothing → the client detects a dead process instead).
        if args.run_id:
            _write_result(args.run_id, {"status": "failed", "error": repr(exc)}, ledger=jsonl_path)
        raise
    run.monitor.write_markdown(md_path)

    if args.run_id:
        _write_result(args.run_id, {
            "status": "done",
            "verdict": run.verdict.model_dump(mode="json"),
            "final_state": json.loads(json.dumps(run.final_state, default=jsonable)),
            "report_jsonl": str(run.report_jsonl) if run.report_jsonl else None,
            "report_latex": str(run.report_latex) if run.report_latex else None,
            "report_pdf": str(run.report_pdf) if run.report_pdf else None,
            "report_html": str(run.report_html) if run.report_html else None,
        }, ledger=jsonl_path)

    if args.format == "json":
        out: dict = {
            "verdict": run.verdict.model_dump(mode="json"),
            "monitor_jsonl": str(jsonl_path),
            "monitor_markdown": str(md_path),
        }
        if run.report_jsonl:
            out["report_jsonl"] = str(run.report_jsonl)
        if run.report_latex:
            out["report_latex"] = str(run.report_latex)
        if run.report_pdf:
            out["report_pdf"] = str(run.report_pdf)
        if run.report_html:
            out["report_html"] = str(run.report_html)
        print(json.dumps(out, indent=2, sort_keys=True))
    else:
        # The derived end-of-run digest first (cost, wall clock, tools authored, reports), then
        # the verdict fields this CLI has always printed.
        print(run.summary())
        print(f"Accepted: {getattr(run.verdict, 'accepted', None)}")
        print("")
        print(getattr(run.verdict, "rationale", None) or getattr(run.verdict, "summary", ""))
        print("")
        print(f"Monitor JSONL: {jsonl_path}")
        print(f"Monitor Markdown: {md_path}")
        if run.report_jsonl:
            print(f"Report JSONL:   {run.report_jsonl}")
        if run.report_latex:
            print(f"Report LaTeX:   {run.report_latex}")
        if run.report_pdf:
            print(f"Report PDF:     {run.report_pdf}")
        if run.report_html:
            print(f"Report HTML:    {run.report_html}")
    return 0


__all__ = ["build_parser", "main"]

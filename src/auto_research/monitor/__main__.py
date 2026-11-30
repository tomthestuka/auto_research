"""``python -m auto_research.monitor metrics <ledger dir>``: a run's counters (``monitor.metrics``)
computed from its ledger, for any run, finished or live; it writes nothing."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m auto_research.monitor")
    commands = parser.add_subparsers(dest="command", required=True)
    metrics = commands.add_parser("metrics", help="a run's counters, computed from its ledger")
    metrics.add_argument("ledger", help="the run's ledger folder (holding monitor.jsonl), or a ledger JSONL file")
    metrics.add_argument("--receipts", default=None,
                         help="the run's receipts folder (default: receipts beside the ledger)")
    metrics.add_argument("--json", action="store_true", help="print the counters as JSON")
    args = parser.parse_args(argv)

    from auto_research.monitor.metrics import ledger_file, ledger_metrics, render_metrics

    if not ledger_file(args.ledger).is_file():
        parser.error(f"no ledger at {ledger_file(args.ledger)}")
    found = ledger_metrics(args.ledger, receipts=args.receipts)
    sys.stdout.write(json.dumps(found, indent=1, sort_keys=True) + "\n" if args.json else render_metrics(found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

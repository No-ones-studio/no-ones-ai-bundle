"""``notostack report`` subcommand: parser wiring and the read-only run."""

import argparse
import sys
from pathlib import Path

from notostack.catalog import CLAUDE_TIERS, CatalogError
from notostack.ccusage import RunReport
from notostack.ledger import LedgerTooNew
from notostack.report import DEFAULT_DAYS, build_report
from notostack.report_render import render_json, render_text

FAILURE_EXIT_CODE = 1


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {text!r}") from exc
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def add_parsers(subcommands: argparse._SubParsersAction) -> None:
    parser = subcommands.add_parser("report", help="summarize usage, hook decisions and ledger (read-only)")
    parser.add_argument("--days", type=_positive_int, default=DEFAULT_DAYS, help="window in days (default 7)")
    parser.add_argument("--json", action="store_true", help="print machine-readable output")
    parser.add_argument(
        "--baseline", choices=CLAUDE_TIERS, default=None,
        help="price decisions with no requested model on this tier, labelled as assumed (default: none, no saving)",
    )
    parser.add_argument("--claude-dir", type=Path, default=None, help="Claude Code config dir (default ~/.claude)")


def run(args: argparse.Namespace, home: Path, claude_dir: Path, now: float, ccusage_run: RunReport) -> int:
    try:
        report = build_report(home, args.claude_dir or claude_dir, now, args.days, args.baseline, ccusage_run)
    except (CatalogError, LedgerTooNew) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    print(render_json(report) if args.json else render_text(report), end="")
    return 0

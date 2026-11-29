"""`llmmanager status`: print the status and counts of a queue run."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Optional

from llmmanager import report, runstate, wiring
from llmmanager.cli import EXIT_OK, add_site_argument, site_from_args
from llmmanager.errors import LlmManagerError


def _select_run(runs_dir: Path, run_id: Optional[str]) -> Optional[runstate.RunDir]:
    if run_id is not None:
        if "/" in run_id or "\\" in run_id or run_id in ("", ".", "..", runstate.ADHOC_DIR):
            raise LlmManagerError("invalid run id: %r" % (run_id,))
        target = runstate.RunDir(runs_dir, run_id)
        if not target.path.is_dir():
            raise LlmManagerError("run not found: %s" % run_id)
        return target
    return runstate.latest_run(runs_dir)


def _run(args: argparse.Namespace) -> int:
    site = site_from_args(args)
    _, runs_dir = wiring.resolve_dirs(site, Path.cwd())
    run_dir = _select_run(runs_dir, args.run_id)
    if run_dir is None:
        print("no runs found")
        return EXIT_OK
    print(report.build_status(run_dir))
    return EXIT_OK


def register(subparsers) -> None:
    """Register the ``status`` subcommand."""
    parser = subparsers.add_parser("status", help="show status of the latest or specified run")
    add_site_argument(parser)
    parser.add_argument("--run", dest="run_id", default=None, metavar="ID", help="run id to inspect")
    parser.set_defaults(func=_run)

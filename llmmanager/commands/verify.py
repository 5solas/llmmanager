"""`llmmanager verify`: run machine checks for one task without invoking an agent."""

from __future__ import annotations

import argparse
from pathlib import Path

from llmmanager import checks, taskfile
from llmmanager.cli import EXIT_FAILED, EXIT_OK, add_site_argument, site_from_args
from llmmanager.site import DEFAULT_LIMITS, DEFAULT_SITE_PATH, expand_path


def _check_timeout(args: argparse.Namespace) -> int:
    if args.site != DEFAULT_SITE_PATH or Path(args.site).exists():
        site = site_from_args(args)
        return int(site.limit("check_timeout_s"))
    return int(DEFAULT_LIMITS["check_timeout_s"])


def _run(args: argparse.Namespace) -> int:
    timeout_s = _check_timeout(args)
    task = taskfile.load_task(Path(args.task))
    cwd = Path.cwd()
    if args.workdir:
        workdir = (cwd / expand_path(args.workdir)).resolve()
    elif task.workdir is not None:
        workdir = (cwd / task.workdir).resolve()
    else:
        workdir = cwd.resolve()

    if not task.deliverables and not task.checks:
        print("nothing to verify by machine")
        return EXIT_OK

    report = checks.run_checks(task, workdir, timeout_s=timeout_s)
    summary = report.summary()
    if summary:
        print(summary)
    return EXIT_OK if report.ok else EXIT_FAILED


def register(subparsers) -> None:
    """Register the ``verify`` subcommand."""
    parser = subparsers.add_parser("verify", help="run deliverables and check commands for a task file")
    parser.add_argument("task", metavar="TASK.md", help="path to the task file")
    add_site_argument(parser)
    parser.add_argument("--workdir", default=None, help="working directory override")
    parser.set_defaults(func=_run)

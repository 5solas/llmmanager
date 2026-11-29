"""`llmmanager run`: execute ready tasks from the queue with checks, review and git safety."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from llmmanager import preflight, report, runner, runstate, strategies, wiring
from llmmanager.cli import EXIT_FAILED, EXIT_OK, EXIT_USAGE, add_site_argument, site_from_args
from llmmanager.contracts import STATUS_ERROR, STATUS_FAILED
from llmmanager.queue import Queue


def _open_run_dir(runs_dir: Path) -> runstate.RunDir:
    latest = runstate.latest_run(runs_dir)
    if latest is not None and latest.load_state().get("status") == "running":
        return latest
    return runstate.new_run_dir(runs_dir)


def _run(args: argparse.Namespace) -> int:
    site = site_from_args(args)
    if not args.skip_preflight:
        check = preflight.check_installed(site)
        if not check.ok:
            print(check.message, file=sys.stderr)
            return EXIT_USAGE

    cwd = Path.cwd()
    queue_dir, runs_dir = wiring.resolve_dirs(site, cwd)
    queue = Queue(queue_dir)
    queue.ensure_dirs()

    ready_tasks = queue.ready_in_order()
    if not ready_tasks:
        for path, message in queue.errors:
            print("warning: invalid task file skipped: %s: %s" % (path, message))
        print("no ready tasks in %s" % queue.dir("ready"))
        return EXIT_OK

    only_ids: Optional[List[str]] = args.only if args.only else None
    selected = [task for task in ready_tasks if task.id in only_ids] if only_ids else ready_tasks
    workdirs = [strategies.task_workdir(task, cwd).resolve() for task in selected]

    run_dir = _open_run_dir(runs_dir)
    wiring.prepare_repositories(workdirs, queue_dir, runs_dir, log=print)

    ctx = wiring.build_context(site, run_dir.path, run_dir.run_id, log=print)
    options = runner.RunOptions(
        base=args.base,
        only_ids=only_ids,
        stop_on_failure=bool(args.stop_on_failure),
        default_workdir=cwd,
    )
    results = runner.run_queue(ctx, queue, run_dir, options)

    report_path = run_dir.write_text("report.md", report.build_report(run_dir))
    print(report.build_status(run_dir))
    print("report: %s" % report_path)

    failed = any(result.status in (STATUS_FAILED, STATUS_ERROR) for result in results)
    return EXIT_FAILED if failed else EXIT_OK


def register(subparsers) -> None:
    """Register the ``run`` subcommand."""
    parser = subparsers.add_parser("run", help="run ready tasks from the queue")
    add_site_argument(parser)
    parser.add_argument(
        "--only",
        action="extend",
        nargs="+",
        default=None,
        metavar="ID",
        help="run only the listed task ids",
    )
    parser.add_argument("--base", default=None, metavar="REF", help="git ref to start the run branch from")
    parser.add_argument(
        "--skip-preflight",
        action="store_true",
        help="skip checking that the installed OpenCode config matches the site file",
    )
    parser.add_argument(
        "--stop-on-failure",
        action="store_true",
        help="skip remaining tasks after the first failed or errored task",
    )
    parser.set_defaults(func=_run)

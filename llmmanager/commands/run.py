"""`llmmanager run`: execute ready tasks from the queue with checks, review and git safety."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from pathlib import Path
from typing import Iterator, List, Optional

from llmmanager import preflight, report, runner, runstate, strategies, wiring
from llmmanager.cli import EXIT_FAILED, EXIT_OK, EXIT_USAGE, add_site_argument, site_from_args
from llmmanager.contracts import STATUS_ERROR, STATUS_FAILED, STATUS_PASSED, STATUS_SKIPPED
from llmmanager.errors import LlmManagerError
from llmmanager.queue import Queue

LOCK_FILE = "run.lock"  # in the runs folder; a file, so it is never taken for a run
# The byte of the lock file that is locked. It lies far behind the text, so the file stays readable.
_LOCK_BYTE = 1 << 30


def _try_lock(descriptor: int) -> bool:
    """Lock the open file for this process without waiting; False when another process holds the lock."""
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(descriptor, _LOCK_BYTE, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        return False
    return True


def _lock_holder(path: Path) -> str:
    """The process id the holder of the lock wrote into the lock file, or "" when it cannot be read."""
    try:
        text = path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return ""
    return text if text.isdigit() else ""


@contextlib.contextmanager
def _queue_run_lock(runs_dir: Path) -> Iterator[None]:
    """Hold the lock of the queue run, so two runs never work on the same queue and run folder at once.

    The lock belongs to the open file, not to the file's presence: the operating system drops
    it when the process ends, however it ends. A lock file left by a run that was killed
    therefore never blocks the next run.
    """
    path = Path(runs_dir) / LOCK_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(str(path), os.O_RDWR | os.O_CREAT)
    except OSError as exc:
        raise LlmManagerError("cannot open the run lock file %s: %s" % (path, exc.strerror or exc))
    try:
        try:
            locked = _try_lock(descriptor)
        except OSError as exc:
            # A file system without file locks (some network shares): better to run unprotected than not at all.
            print("warning: cannot lock %s (%s); a second run started now is not refused" % (path, exc.strerror or exc))
            locked = True
        if not locked:
            holder = _lock_holder(path)
            raise LlmManagerError(
                "another run is in progress in %s%s; wait until it ends, then start the run again"
                % (runs_dir, " (process %s)" % holder if holder else "")
            )
        try:
            # The process id, for a person who wonders which run holds the lock.
            os.lseek(descriptor, 0, os.SEEK_SET)
            os.ftruncate(descriptor, 0)
            os.write(descriptor, b"%d\n" % os.getpid())
            yield
        finally:
            os.ftruncate(descriptor, 0)  # an empty lock file: no run holds it
    finally:
        os.close(descriptor)  # closing the file releases the lock


def _open_run_dir(runs_dir: Path) -> runstate.RunDir:
    """The interrupted run to continue, else a new run. Call it only while holding the run lock."""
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

    # First, before anything is written under the runs folder: a repository that is refused here
    # (it tracks queue or run files) must not be left with a lock file or an empty run folder.
    wiring.prepare_repositories(workdirs, queue_dir, runs_dir, log=print)

    # A latest run in state "running" is an interrupted one only when no live process holds the lock.
    with _queue_run_lock(runs_dir):
        run_dir = _open_run_dir(runs_dir)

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
    passed = any(result.status == STATUS_PASSED for result in results)
    skipped = any(result.status == STATUS_SKIPPED for result in results)
    if not failed and not passed and skipped:
        print("no task passed; all scheduled tasks were skipped")
        return EXIT_FAILED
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

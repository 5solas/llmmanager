"""Standalone strategy commands: ``compete``, ``refine``, ``vote`` and ``panel``."""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import List, Set, Tuple

from llmmanager import runner, runstate, strategies, taskfile, wiring
from llmmanager.cli import EXIT_FAILED, EXIT_OK, add_site_argument, site_from_args
from llmmanager.contracts import (
    STATUS_PASSED,
    STRATEGY_COMPETE,
    STRATEGY_PANEL,
    STRATEGY_REFINE,
    STRATEGY_VOTE,
    Task,
    TaskResult,
)
from llmmanager.errors import LlmManagerError, TaskFileError
from llmmanager.site import expand_path

_PLAIN_CRITERION = "The result fully addresses the request"
_INVALID_ID_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


class _SingleTaskQueue:
    """In-memory one-task queue for running file-modifying strategies through ``runner.run_queue``."""

    def __init__(self, task: Task) -> None:
        self._task = task
        self.errors: List[Tuple[Path, str]] = []

    def ready_in_order(self) -> List[Task]:
        return [self._task]

    def done_ids(self) -> Set[str]:
        return set()

    def unmet_dependencies(self, task: Task, satisfied: Set[str]) -> List[str]:
        return []

    def move(self, task: Task, state: str) -> Path:
        return task.path if task.path is not None else Path(task.id)


def _derive_task_id(path: Path) -> str:
    cleaned = _INVALID_ID_CHARS.sub("-", path.stem).strip(".")
    return cleaned or "task"


def _load_task_or_request(path: Path) -> Task:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise LlmManagerError("task or request file not found: %s" % path)
    except OSError as exc:
        raise LlmManagerError("cannot read %s: %s" % (path, exc.strerror or exc))
    except UnicodeDecodeError:
        raise LlmManagerError("file is not valid UTF-8 text: %s" % path)

    try:
        return taskfile.parse_task(text, path)
    except TaskFileError:
        if not text.strip():
            raise LlmManagerError("request file is empty: %s" % path)
        return Task(
            id=_derive_task_id(path),
            title=path.stem,
            goal=text.strip(),
            criteria=[_PLAIN_CRITERION],
            path=path,
            raw=text,
        )


def _apply_overrides(task: Task, strategy_name: str, args: argparse.Namespace) -> None:
    task.strategy = strategy_name
    if strategy_name == STRATEGY_COMPETE:
        if args.candidates is not None:
            task.options["candidates"] = str(args.candidates)
        if args.pick is not None:
            task.options["pick"] = args.pick
    elif strategy_name == STRATEGY_REFINE:
        if args.rounds is not None:
            task.options["rounds"] = str(args.rounds)
    elif strategy_name == STRATEGY_VOTE:
        if args.samples is not None:
            task.options["samples"] = str(args.samples)
    elif strategy_name == STRATEGY_PANEL:
        task.options["review_only"] = "1"

    problems = taskfile.validate_task(task)
    if problems:
        raise TaskFileError("%s: %s" % (task.path or task.id, "; ".join(problems)))


def _print_result(result: TaskResult) -> None:
    print("status: %s" % result.status)
    if result.status != STATUS_PASSED and result.reason:
        print("reason: %s" % result.reason)
    for key in sorted(result.extra):
        if not (key.endswith("_file") or key.endswith("_files")):
            continue
        value = result.extra[key]
        paths = value if isinstance(value, list) else [value]
        for item in paths:
            if item:
                print("%s: %s" % (key, item))
    if result.branch:
        print("branch: %s" % result.branch)


def _run_strategy(strategy_name: str, args: argparse.Namespace) -> int:
    site = site_from_args(args)
    task = _load_task_or_request(Path(args.task))
    _apply_overrides(task, strategy_name, args)

    cwd = Path.cwd()
    queue_dir, runs_dir = wiring.resolve_dirs(site, cwd)
    if args.workdir:
        workdir = (cwd / expand_path(args.workdir)).resolve()
    elif task.workdir is not None:
        workdir = (cwd / task.workdir).resolve()
    else:
        workdir = cwd.resolve()

    run_dir = runstate.new_run_dir(runs_dir, adhoc=True)
    ctx = wiring.build_context(site, run_dir.path, run_dir.run_id, log=print)

    if strategy_name in (STRATEGY_COMPETE, STRATEGY_REFINE):
        task.workdir = workdir
        wiring.prepare_repositories([workdir], queue_dir, runs_dir, log=print)
        results = runner.run_queue(
            ctx,
            _SingleTaskQueue(task),
            run_dir,
            runner.RunOptions(default_workdir=workdir),
        )
        result = results[0]
    else:
        task_dir = run_dir.task_dir(task.id)
        execute_fn = strategies.get_strategy(strategy_name)
        result = execute_fn(task, ctx, workdir, task_dir)
        result.workdir = str(workdir)
        run_dir.append_result(result)
        run_dir.save_state(
            {
                "status": "finished",
                "run_id": run_dir.run_id,
                "tasks": [task.id],
                "counts": {result.status: 1},
            }
        )

    _print_result(result)
    return EXIT_OK if result.status == STATUS_PASSED else EXIT_FAILED


def register(subparsers) -> None:
    """Register the ``compete``, ``refine``, ``vote`` and ``panel`` subcommands."""
    compete_parser = subparsers.add_parser("compete", help="run competing candidates and pick the best")
    compete_parser.add_argument("task", metavar="TASK.md", help="task file or plain text request")
    add_site_argument(compete_parser)
    compete_parser.add_argument("--workdir", default=None, help="working directory override")
    compete_parser.add_argument("--candidates", type=int, default=None, metavar="N", help="number of candidates")
    compete_parser.add_argument(
        "--pick",
        choices=("model", "human"),
        default=None,
        help="who picks between passing candidates",
    )
    compete_parser.set_defaults(func=lambda args: _run_strategy(STRATEGY_COMPETE, args))

    refine_parser = subparsers.add_parser("refine", help="iteratively draft, critique and fix")
    refine_parser.add_argument("task", metavar="TASK.md", help="task file or plain text request")
    add_site_argument(refine_parser)
    refine_parser.add_argument("--workdir", default=None, help="working directory override")
    refine_parser.add_argument("--rounds", type=int, default=None, metavar="N", help="maximum number of passes")
    refine_parser.set_defaults(func=lambda args: _run_strategy(STRATEGY_REFINE, args))

    vote_parser = subparsers.add_parser("vote", help="ask independent sessions and adopt the majority answer")
    vote_parser.add_argument("task", metavar="TASK.md", help="task file or plain text request")
    add_site_argument(vote_parser)
    vote_parser.add_argument("--workdir", default=None, help="working directory override")
    vote_parser.add_argument("--samples", type=int, default=None, metavar="N", help="number of samples")
    vote_parser.set_defaults(func=lambda args: _run_strategy(STRATEGY_VOTE, args))

    panel_parser = subparsers.add_parser("panel", help="review existing work with a multi-lens panel")
    panel_parser.add_argument("task", metavar="TASK.md", help="task file or plain text request")
    add_site_argument(panel_parser)
    panel_parser.add_argument("--workdir", default=None, help="working directory override")
    panel_parser.set_defaults(func=lambda args: _run_strategy(STRATEGY_PANEL, args))
